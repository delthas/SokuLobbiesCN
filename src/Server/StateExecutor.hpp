#ifndef SOKULOBBIES_STATE_EXECUTOR_HPP
#define SOKULOBBIES_STATE_EXECUTOR_HPP

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <future>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <type_traits>
#include <unordered_map>
#include <vector>

// One owner, bounded FIFO. Reserved tasks keep cleanup/console work admissible
// under ingress pressure, but do not overtake earlier events.
class StateExecutor {
public:
	struct Limits { size_t tasks = 8192, bytes = 16 * 1024 * 1024, perSource = 256, reserved = 1024; };
	struct Stats {
		size_t pending = 0, bytes = 0, peak = 0;
		uint64_t completed = 0, backpressure = 0, failures = 0;
		std::chrono::milliseconds oldest{0}, maxWait{0}, maxHandler{0};
	};
	StateExecutor() : StateExecutor(Limits{}) {}
	explicit StateExecutor(Limits limits) : _limits(limits), _worker([this] { _run(); }) {}
	~StateExecutor() { stop(); }
	StateExecutor(const StateExecutor &) = delete;
	bool isOwner() const { return _current == this; }
	void requireOwner() const { if (!isOwner()) throw std::logic_error("lobby state accessed outside its owner"); }
	bool accepting() const { std::lock_guard<std::mutex> lock(_mutex); return !_stopping; }
	bool post(uint64_t source, size_t bytes, std::function<void()> work, bool reserved = false) {
		std::lock_guard<std::mutex> lock(_mutex);
		const auto found = _sources.find(source);
		const auto count = found == _sources.end() ? 0 : found->second;
		const auto cap = _limits.tasks + (reserved ? _limits.reserved : 0);
		const auto byteCap = _limits.bytes + (reserved ? _limits.reserved * 256 : 0);
		if (_stopping || _stats.pending >= cap || bytes > byteCap || _stats.bytes > byteCap - bytes ||
			(!reserved && source && count >= _limits.perSource)) { ++_stats.backpressure; return false; }
		const bool empty = _queue.empty();
		_queue.push_back({source, bytes, std::move(work), Clock::now()});
		++_sources[source]; ++_stats.pending; _stats.bytes += bytes;
		_stats.peak = (std::max)(_stats.peak, _stats.pending);
		if (empty) _ready.notify_one();
		return true;
	}
	// Registration rechecks capacity under the post mutex, closing the
	// failed-post/completion race. Only one waiter per transport is retained.
	void onSpace(uint64_t source, size_t bytes, bool reserved, std::function<void()> notify) {
		bool available;
		{
			std::lock_guard<std::mutex> lock(_mutex);
			available = _stopping || canPost(source, bytes, reserved);
			if (!available) _waiters[source] = {bytes, reserved, std::move(notify)};
		}
		if (available) notify();
	}
	template<class F> auto invoke(F &&function) -> std::invoke_result_t<F> {
		if (isOwner()) return function();
		using Result = std::invoke_result_t<F>;
		auto task = std::make_shared<std::packaged_task<Result()>>(std::forward<F>(function));
		auto result = task->get_future();
		while (!post(0, 0, [task] { (*task)(); }, true)) {
			std::unique_lock<std::mutex> lock(_mutex);
			if (_stopping) throw std::runtime_error("state executor unavailable");
			_space.wait_for(lock, std::chrono::milliseconds(10));
		}
		return result.get();
	}
	Stats stats() const {
		std::lock_guard<std::mutex> lock(_mutex);
		auto result = _stats;
		if (!_queue.empty()) result.oldest = std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - _queue.front().enqueued);
		return result;
	}
	void stop() {
		if (isOwner()) throw std::logic_error("state owner cannot join itself");
		{ std::lock_guard<std::mutex> lock(_mutex); _stopping = true; }
		_ready.notify_all();
		_space.notify_all();
		if (_worker.joinable()) _worker.join();
	}
private:
	using Clock = std::chrono::steady_clock;
	struct Task { uint64_t source; size_t bytes; std::function<void()> work; Clock::time_point enqueued; };
	struct Waiter { size_t bytes; bool reserved; std::function<void()> notify; };
	inline static thread_local StateExecutor *_current = nullptr;
	mutable std::mutex _mutex;
	std::condition_variable _ready, _space;
	std::deque<Task> _queue;
	std::unordered_map<uint64_t, size_t> _sources;
	std::unordered_map<uint64_t, Waiter> _waiters;
	Limits _limits;
	Stats _stats;
	bool _stopping = false;
	std::thread _worker;
	bool canPost(uint64_t source, size_t bytes, bool reserved) const {
		const auto found = _sources.find(source);
		const auto count = found == _sources.end() ? 0 : found->second;
		const auto cap = _limits.tasks + (reserved ? _limits.reserved : 0);
		const auto byteCap = _limits.bytes + (reserved ? _limits.reserved * 256 : 0);
		return _stats.pending < cap && bytes <= byteCap && _stats.bytes <= byteCap - bytes &&
			(reserved || !source || count < _limits.perSource);
	}
	void _run() {
		_current = this;
		std::vector<Task> batch;
		batch.reserve(32);
		std::vector<std::function<void()>> notifications;
		while (true) {
			batch.clear();
			{
				std::unique_lock<std::mutex> lock(_mutex);
				_ready.wait(lock, [&] { return _stopping || !_queue.empty(); });
				if (_queue.empty()) break;
				const auto count = (std::min)(_queue.size(), size_t{32});
				for (size_t i = 0; i < count; ++i) { batch.push_back(std::move(_queue.front())); _queue.pop_front(); }
			}
			for (auto &task : batch) {
				const auto started = Clock::now();
				bool failed = false;
				try { task.work(); } catch (...) { failed = true; }
				task.work = {}; // Release completed payloads before accounting capacity.
				{
					std::lock_guard<std::mutex> lock(_mutex);
					--_stats.pending; _stats.bytes -= task.bytes; ++_stats.completed;
					if (failed) ++_stats.failures;
					_stats.maxWait = (std::max)(_stats.maxWait, std::chrono::duration_cast<std::chrono::milliseconds>(started - task.enqueued));
					_stats.maxHandler = (std::max)(_stats.maxHandler, std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - started));
					if (--_sources[task.source] == 0) _sources.erase(task.source);
				}
			}
			notifications.clear();
			{
				std::lock_guard<std::mutex> lock(_mutex);
				for (auto it = _waiters.begin(); it != _waiters.end();) {
					if (_stopping || canPost(it->first, it->second.bytes, it->second.reserved)) {
						notifications.push_back(std::move(it->second.notify)); it = _waiters.erase(it);
					} else ++it;
				}
			}
			_space.notify_all();
			for (auto &notify : notifications) { try { notify(); } catch (...) {} }
		}
		_current = nullptr;
	}
};

#endif

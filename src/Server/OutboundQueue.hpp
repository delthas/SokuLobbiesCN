#ifndef SOKULOBBIES_OUTBOUND_QUEUE_HPP
#define SOKULOBBIES_OUTBOUND_QUEUE_HPP

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <list>
#include <memory>
#include <unordered_map>
#include <vector>

// The connection owns synchronization. FIFO is never priority-reordered: control
// reserves capacity by evicting only whole, unstarted best-effort frames.
class OutboundQueue {
public:
	OutboundQueue() = default;
	OutboundQueue(const OutboundQueue &) = delete;
	OutboundQueue &operator=(const OutboundQueue &) = delete;
	using Clock = std::chrono::steady_clock;
	using Payload = std::shared_ptr<const std::vector<char>>;
	enum class Traffic { Control, Chat, Position };
	enum class Result { Queued, Dropped, Overflow };
	static constexpr size_t MAX_BYTES = 4 * 1024 * 1024;
	static constexpr size_t MAX_FRAMES = 4096;
	static constexpr size_t SOFT_BYTES = 256 * 1024;
	static constexpr size_t CHAT_BYTES = 128 * 1024;
	struct Frame {
		Payload data;
		Traffic traffic;
		uint64_t key;
		size_t offset = 0;
		bool started = false;
		Clock::time_point enqueuedAt = Clock::now();
	};
	struct Stats {
		size_t bytes = 0, peak = 0, frames = 0;
		uint64_t droppedChat = 0, droppedPosition = 0, coalescedPosition = 0;
	};
	static Payload copy(const void *data, size_t size) {
		const auto *bytes = static_cast<const char *>(data);
		return std::make_shared<const std::vector<char>>(bytes, bytes + size);
	}
	Result push(Payload data, Traffic traffic = Traffic::Control, uint64_t key = 0) {
		if (!data || data->empty()) return Result::Queued;
		const auto size = data->size();
		if (traffic == Traffic::Position) {
			auto old = _positions.find(key);
			if (old != _positions.end() && !old->second->started) {
				erase(old->second);
				++_stats.coalescedPosition;
			}
		} else {
			// All non-position events are ordering barriers, including chat.
			_positions.clear();
		}
		if (traffic != Traffic::Control && (size > SOFT_BYTES || _stats.bytes > SOFT_BYTES - size ||
			_queue.size() >= MAX_FRAMES - 256 || (traffic == Traffic::Chat && (_chatBytes + size > CHAT_BYTES)))) {
			drop(traffic); return Result::Dropped;
		}
		if (traffic == Traffic::Control && size <= MAX_BYTES) {
			for (auto it = _queue.begin(); it != _queue.end() &&
				(_stats.bytes > MAX_BYTES - size || _queue.size() >= MAX_FRAMES);) {
				if (!it->started && it->traffic != Traffic::Control) { drop(it->traffic); it = erase(it); }
				else ++it;
			}
		}
		if (size > MAX_BYTES || _stats.bytes > MAX_BYTES - size || _queue.size() >= MAX_FRAMES)
			return Result::Overflow;
		_queue.push_back({std::move(data), traffic, key});
		if (traffic == Traffic::Position) _positions[key] = std::prev(_queue.end());
		_stats.bytes += size;
		if (traffic == Traffic::Chat) _chatBytes += size;
		_stats.peak = (std::max)(_stats.peak, _stats.bytes);
		return Result::Queued;
	}
	bool empty() const { return _queue.empty(); }
	Frame &front() { return _queue.front(); }
	const Frame &front() const { return _queue.front(); }
	void consume(size_t count) {
		auto &frame = front();
		frame.offset += count;
		_stats.bytes -= count;
		if (frame.traffic == Traffic::Chat) _chatBytes -= count;
		if (frame.offset == frame.data->size()) erase(_queue.begin());
	}
	// A pinned frame may be inside send() with the producer lock released. Never
	// remove it, even if that particular send eventually reports zero progress.
	void discardUnstarted() {
		for (auto it = _queue.begin(); it != _queue.end();)
			if (!it->started) it = erase(it); else ++it;
		_positions.clear();
	}
	Stats stats() const { auto result = _stats; result.frames = _queue.size(); return result; }
	bool chatGapPending() const { return _chatGap; }
	void clearChatGap() { _chatGap = false; }

private:
	using Iterator = std::list<Frame>::iterator;
	std::list<Frame> _queue;
	std::unordered_map<uint64_t, Iterator> _positions;
	Stats _stats;
	size_t _chatBytes = 0;
	bool _chatGap = false;
	void drop(Traffic traffic) {
		if (traffic == Traffic::Chat) { ++_stats.droppedChat; _chatGap = true; }
		else ++_stats.droppedPosition;
	}
	Iterator erase(Iterator it) {
		_stats.bytes -= it->data->size() - it->offset;
		if (it->traffic == Traffic::Chat) _chatBytes -= it->data->size() - it->offset;
		auto position = _positions.find(it->key);
		if (it->traffic == Traffic::Position && position != _positions.end() && position->second == it)
			_positions.erase(position);
		return _queue.erase(it);
	}
};

#endif

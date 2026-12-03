#pragma once

#include "RooftopFireworksSimulation.hpp"
#include <atomic>
#include <cstdint>
#include <memory>
#include <string>
#include <thread>
#include <utility>

namespace RooftopFX {

// Approximate shared playback using the room identity and the caller's UTC clock.
// setRoom/update/ready and the supplied display belong to the game thread only.
// The worker owns a separate Simulation and never accesses game or D3D objects.
class SharedTimeline {
public:
	static constexpr int kTicksPerSecond = 60;
	// Eight minutes still divides Beijing midnight exactly and leaves room
	// for both words, the extended year show and its dense encore to drain.
	static constexpr int kSegmentSeconds = 480;
	static constexpr int kQuietSeconds = 8;
	static constexpr int kGrandQuietSeconds = 12;
	static constexpr int kSegmentTicks = kSegmentSeconds * kTicksPerSecond;
	static constexpr int kEmissionTicks = (kSegmentSeconds - kQuietSeconds) * kTicksPerSecond;
	static constexpr int kGrandEmissionTicks = (kSegmentSeconds - kGrandQuietSeconds) * kTicksPerSecond;
	static constexpr int kMaxSynchronousTicks = 8;
	static constexpr std::int64_t kSegmentMilliseconds = kSegmentSeconds * 1000;

	SharedTimeline() = default;
	~SharedTimeline() { _cancelWorker(); }
	SharedTimeline(const SharedTimeline &) = delete;
	SharedTimeline &operator=(const SharedTimeline &) = delete;
	SharedTimeline(SharedTimeline &&) = delete;
	SharedTimeline &operator=(SharedTimeline &&) = delete;

	void reset() { _cancelWorker(); _ready=_valid=false; }
	void setRoom(std::string room)
	{
		if (_hasRoom && room == _room)
			return;
		_ready = _valid = false;
		_cancelWorker();
		_room = std::move(room);
		_hasRoom = true;
	}
	void setNewYearRehearsal(std::int64_t milliseconds)
	{
		_rehearsalUtc=milliseconds>0&&milliseconds<4102444800000LL?milliseconds:0;
		const std::time_t seconds=static_cast<std::time_t>(_rehearsalUtc/1000+8*3600);
		std::tm date{};
		if(gmtime_s(&date,&seconds)!=0){_rehearsalUtc=0;return;}
		std::tm next{};next.tm_year=date.tm_year+1;next.tm_mday=1;
		_rehearsalNewYear=(_mkgmtime64(&next)-8*3600)*1000;
	}

	// Returns false while a late join, clock jump or room change is rebuilding.
	// The caller must hide display whenever ready() is false. In that state its
	// vectors may have been moved to the worker for an inexpensive forward seek.
	bool update(Simulation &display, std::int64_t unixMilliseconds)
	{
		// A local, one-time rehearsal. Align the preceding segment as well so
		// its ordinary SOKU has naturally cleared before the test countdown.
		if(_rehearsalUtc&&unixMilliseconds>=_rehearsalUtc-kSegmentMilliseconds&&
			unixMilliseconds<_rehearsalUtc+kSegmentMilliseconds)
			unixMilliseconds=_rehearsalNewYear+(unixMilliseconds-_rehearsalUtc);
		_ready = false;
		_lastSynchronousTicks = 0;
		if (!_hasRoom)
			return false;
		const auto segment = segmentFor(unixMilliseconds);
		const int target = tickFor(unixMilliseconds);

		if (_job) {
			// A backwards clock adjustment needs the original deterministic
			// history; continuing an advanced simulation cannot rewind it.
			if (_job->segment != segment ||
				target < _job->target.load(std::memory_order_relaxed)) {
				_cancelWorker();
				_valid = false;
			} else {
				_job->target.store(target, std::memory_order_relaxed);
				if (!_job->finished.load(std::memory_order_acquire))
					return false;
				_worker.join(); // finished publishes all result fields first.
				if (_job->failed || !_job->simulation) {
					_job.reset();
					_valid = false;
					return false;
				}
				_segment = _job->segment;
				_tick = _job->tick;
				display = std::move(*_job->simulation);
				_job.reset();
				_valid = true;
			}
		}

		if (!_valid || _segment != segment || target < _tick) {
			_valid = false;
			_startWorker(segment, target);
			return false;
		}
		if (target - _tick > kMaxSynchronousTicks) {
			// Reuse the existing state for long forward gaps. No replay from
			// tick zero, and no unbounded catch-up on the game/render thread.
			auto baseline = std::make_unique<Simulation>(std::move(display));
			const int baselineTick = _tick;
			_valid = false;
			_startWorker(segment, target, std::move(baseline), baselineTick);
			return false;
		}
		while (_tick < target) {
			_step(display, _tick);
			++_lastSynchronousTicks;
		}
		_ready = true;
		return true;
	}

	bool ready() const { return _ready; }
	int currentTick() const { return _valid ? _tick : -1; }
	int lastSynchronousTicks() const { return _lastSynchronousTicks; }
	std::uint64_t backgroundBuildCount() const { return _buildCount; }

	static std::int64_t segmentFor(std::int64_t milliseconds)
	{
		auto segment = milliseconds / kSegmentMilliseconds;
		if (milliseconds % kSegmentMilliseconds < 0)
			--segment;
		return segment;
	}

	static int tickFor(std::int64_t milliseconds)
	{
		auto phase = milliseconds % kSegmentMilliseconds;
		if (phase < 0)
			phase += kSegmentMilliseconds;
		return static_cast<int>(phase * kTicksPerSecond / 1000);
	}

	static std::uint32_t seedFor(const std::string &room, std::int64_t segment)
	{
		// FNV-1a with a fixed byte order: never std::hash, process timing or
		// the server address. Mirrors hosting the same room receive one show.
		std::uint32_t hash = 2166136261u;
		for (unsigned char byte : room) {
			hash ^= byte;
			hash *= 16777619u;
		}
		hash ^= 0xffu;
		hash *= 16777619u;
		const auto epoch = static_cast<std::uint64_t>(segment);
		for (unsigned i = 0; i < 8; ++i) {
			hash ^= static_cast<std::uint32_t>((epoch >> (i * 8)) & 0xffu);
			hash *= 16777619u;
		}
		return hash ? hash : Simulation::kDefaultSeed;
	}

private:
	struct Job {
		std::atomic<bool> cancel{false};
		std::atomic<bool> finished{false};
		std::atomic<int> target{0};
		std::int64_t segment = 0;
		std::uint32_t seed = 0;
		int tick = 0;
		bool failed = false;
		std::unique_ptr<Simulation> simulation;
	};

	std::string _room;
	std::unique_ptr<Job> _job;
	std::thread _worker;
	std::int64_t _segment = 0;
	std::int64_t _rehearsalUtc=0,_rehearsalNewYear=0;
	int _tick = 0;
	int _lastSynchronousTicks = 0;
	std::uint64_t _buildCount = 0;
	bool _hasRoom = false;
	bool _valid = false;
	bool _ready = false;

	static void _step(Simulation &simulation, int &tick)
	{
		// Give giant flowers twelve seconds to finish, while ordinary shells
		// keep launching four seconds longer before the shared segment ends.
		// Reserve time for the complete year-plus-long-show chain.
		simulation.setWordEmissionEnabled(tick < (kSegmentSeconds-50)*60 && simulation.wordShowsStarted()<(simulation.newYearSegment()?2u:1u));
		simulation.setYearEmissionEnabled(tick < (kSegmentSeconds-200)*60);
		simulation.setThemeEmissionEnabled(tick < (kSegmentSeconds-35)*60);
		simulation.setWaveEmissionEnabled(tick < (kSegmentSeconds-120)*60);
		simulation.setGrandEmissionEnabled(tick < kGrandEmissionTicks);
		simulation.setEmissionEnabled(tick < kEmissionTicks);
		simulation.step(1.f / static_cast<float>(kTicksPerSecond));
		++tick;
	}

	void _cancelWorker()
	{
		if (_job)
			_job->cancel.store(true, std::memory_order_relaxed);
		// Cancellation is checked once per bounded 1/60 step. Joining is
		// necessary: no detached worker may execute after a DLL is unloaded.
		if (_worker.joinable())
			_worker.join();
		_job.reset();
	}

	void _startWorker(std::int64_t segment, int target,
		std::unique_ptr<Simulation> baseline = {}, int baselineTick = 0)
	{
		try {
			_job = std::make_unique<Job>();
			_job->segment = segment;
			_job->seed = seedFor(_room, segment);
			_job->target.store(target, std::memory_order_relaxed);
			_job->simulation = std::move(baseline);
			_job->tick = baselineTick;
			Job *job = _job.get();
			_worker = std::thread([job]() {
				try {
					if (!job->cancel.load(std::memory_order_relaxed) && !job->simulation) {
						job->simulation = std::make_unique<Simulation>(job->seed);
						job->simulation->resetForSharedSegment(job->seed,job->segment*kSegmentMilliseconds);
					}
					while (!job->cancel.load(std::memory_order_relaxed) &&
						job->tick < job->target.load(std::memory_order_relaxed))
						_step(*job->simulation, job->tick);
				} catch (...) {
					job->failed = true;
				}
				job->finished.store(true, std::memory_order_release);
			});
			++_buildCount;
		} catch (...) {
			_job.reset();
		}
	}
};

} // namespace RooftopFX

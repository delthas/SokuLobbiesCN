#ifndef SOKULOBBIES_FANOUT_BUDGET_HPP
#define SOKULOBBIES_FANOUT_BUDGET_HPP

#include <algorithm>
#include <chrono>
#include <cstdint>

// Serialized by the server's broadcast lock. Charges total recipient wire bytes,
// not just sender bytes. Quiet senders have a reserve busy senders cannot drain.
class FanoutBudget {
public:
	using Clock = std::chrono::steady_clock;
	struct Bucket {
		double tokens, rate, capacity;
		Clock::time_point updated{};
		bool initialized = false;
		Bucket(double rate, double capacity) : tokens(capacity), rate(rate), capacity(capacity) {}
		bool available(size_t bytes, Clock::time_point now) {
			if (!initialized) { initialized = true; updated = now; }
			if (now > updated) { tokens = (std::min)(capacity, tokens + std::chrono::duration<double>(now - updated).count() * rate); updated = now; }
			return tokens >= bytes;
		}
	};
	struct Source {
		Bucket budget{512 * 1024, 512 * 1024};
		Clock::time_point lastAccepted{};
		bool accepted = false;
	};
	struct Stats { uint64_t accepted = 0, dropped = 0, bytes = 0, quietReserve = 0; };
	bool admit(Source &source, size_t bytes, Clock::time_point now = Clock::now()) {
		const bool bulk = _bulk.available(bytes, now);
		const bool reserve = _reserve.available(bytes, now);
		const bool quiet = !source.accepted || now - source.lastAccepted >= std::chrono::seconds(2);
		if (!source.budget.available(bytes, now) || (!bulk && !(quiet && reserve))) { ++_stats.dropped; return false; }
		source.budget.tokens -= bytes;
		if (bulk) _bulk.tokens -= bytes;
		else { _reserve.tokens -= bytes; ++_stats.quietReserve; }
		source.accepted = true; source.lastAccepted = now;
		++_stats.accepted; _stats.bytes += bytes;
		return true;
	}
	Stats stats() const { return _stats; }
private:
	Bucket _bulk{1536 * 1024, 768 * 1024};
	Bucket _reserve{512 * 1024, 512 * 1024};
	Stats _stats;
};

#endif

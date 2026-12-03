#pragma once
#include "RatingRequestStatus.hpp"

inline bool ratingsRelayEligible(RatingRequests::Status failure)
{
	using RatingRequests::State;
	switch (failure.state) {
	case State::Dns: case State::Connect: case State::Timeout: case State::Tls: case State::Transfer:
		return true;
	case State::Http:
		return failure.http == 502 || failure.http == 503 || failure.http == 504;
	default:
		return false; // Never bypass certificate errors, API validation or rate limits.
	}
}

inline constexpr const char *ratingsRelayUrl = "http://43.136.23.115:5510";
inline constexpr const char *ratingsRelayCredentials = "soku:fe652bc5f1074dba8133642e7fd2b68e7a497b92b0b6416ca50201daf9ec8bd8";

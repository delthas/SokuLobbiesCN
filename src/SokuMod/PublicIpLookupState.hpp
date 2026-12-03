#pragma once
#include <chrono>
#include <string>
#include <utility>

inline std::string preferredLobbyAddress(const std::string &server, const std::string &publicIp,
	const std::string &redirect)
{
	return !publicIp.empty() && server == publicIp ? redirect : server;
}

// Owned by the serialized lookup worker; pure state for retry regression tests.
struct PublicIpLookupState {
	using Clock = std::chrono::steady_clock;
	std::string address, failure;
	Clock::time_point retryAfter{};
	bool coolingDown(Clock::time_point now) const { return !failure.empty() && now < retryAfter; }
	void failed(std::string reason, Clock::time_point now) {
		failure = std::move(reason);
		retryAfter = now + std::chrono::seconds(30);
	}
	void succeeded(std::string value) { address = std::move(value); failure.clear(); retryAfter = {}; }
};

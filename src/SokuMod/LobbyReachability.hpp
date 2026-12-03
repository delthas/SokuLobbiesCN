#pragma once
#include <chrono>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <set>
#include <string>
#include <utility>

struct LobbyProbe {
	using Clock = std::chrono::steady_clock;
	bool hidden = false, pending = false;
	unsigned failures = 0;
	Clock::time_point started{}, nextAttempt{};
	bool due(Clock::time_point now) const { return !pending && now >= nextAttempt; }
	void begin(Clock::time_point now) { pending = true; started = now; }
	bool expired(Clock::time_point now) const { return pending && now - started >= std::chrono::seconds(12); }
	bool finish(bool responsive, Clock::time_point now) {
		const bool previous = hidden;
		pending = false;
		if (responsive) { failures = 0; hidden = false; }
		else { if (failures < 3) ++failures; if (failures >= 3) hidden = true; }
		nextAttempt = now + std::chrono::seconds(hidden ? 30 : 20);
		return previous != hidden;
	}
};

class HiddenLobbyStore {
	std::filesystem::path _path;
	mutable std::mutex _mutex;
	std::set<std::string> _hidden;
	static bool valid(const std::string &key) {
		const auto colon = key.find(':');
		if (colon == std::string::npos || colon != key.rfind(':')) return false;
		unsigned parts = 0, number = 0, digits = 0;
		for (size_t i = 0; i <= colon; ++i) {
			const char c = i == colon ? '.' : key[i];
			if (c == '.') {
				if (!digits || number > 255 || ++parts > 4) return false;
				number = digits = 0;
			} else {
				if (c < '0' || c > '9' || ++digits > 3) return false;
				number = number*10 + unsigned(c-'0');
			}
		}
		if (parts != 4 || colon+1 == key.size() || key.size()-colon-1 > 5) return false;
		number = 0;
		for (size_t i=colon+1; i<key.size(); ++i) {
			if (key[i] < '0' || key[i] > '9') return false;
			number = number*10 + unsigned(key[i]-'0');
		}
		return number > 0 && number <= 65535;
	}
public:
	explicit HiddenLobbyStore(std::filesystem::path path) : _path(std::move(path)) {
		std::error_code error;
		const auto bytes = std::filesystem::file_size(_path, error);
		if (!error && bytes > 64*1024) return;
		std::ifstream input(_path);
		std::string line;
		for (unsigned i=0; i<1024 && std::getline(input,line); ++i) {
			if (!line.empty() && line.back()=='\r') line.pop_back();
			if (valid(line)) _hidden.insert(line);
		}
	}
	bool contains(const std::string &key) const {
		std::lock_guard<std::mutex> lock(_mutex);
		return _hidden.count(key) != 0;
	}
	// Called by the connection worker, never the rendering thread.
	void update(const std::string &key, bool hidden) {
		if (!valid(key)) return;
		std::set<std::string> snapshot;
		{
			std::lock_guard<std::mutex> lock(_mutex);
			bool changed = hidden ? (_hidden.size() < 1024 && _hidden.insert(key).second) : _hidden.erase(key) != 0;
			if (!changed) return;
			snapshot = _hidden;
		}
		auto temp = _path; temp += L".tmp";
		{
			std::ofstream output(temp, std::ios::trunc);
			for (const auto &entry : snapshot) output << entry << '\n';
			output.flush();
			if (!output) return;
		}
		std::error_code error;
		std::filesystem::rename(temp, _path, error);
	}
};

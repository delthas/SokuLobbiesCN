#ifndef SOKULOBBIES_ASYNC_LOG_HPP
#define SOKULOBBIES_ASYNC_LOG_HPP

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <list>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>

class AsyncLog {
public:
	enum class Priority { Normal, Critical };
	using Sink = std::function<bool(const std::string &)>;
	using Finalize = std::function<void(std::string &)>;
	struct Stats {
		size_t queuedBytes = 0, queuedRecords = 0, inFlightBytes = 0;
		uint64_t written = 0, droppedNormal = 0, droppedCritical = 0, sinkFailures = 0;
	};
	explicit AsyncLog(Sink sink = {}, size_t limit = 4 * 1024 * 1024);
	~AsyncLog();
	// extraBytes accounts for captured payloads and expected formatting growth.
	bool push(std::string line, Priority priority = Priority::Normal, Finalize finalize = {}, size_t extraBytes = 0);
	Stats stats() const;
	bool flush(std::chrono::milliseconds timeout);
private:
	struct Record { std::string text; Priority priority; Finalize finalize; size_t bytes = 0; };
	mutable std::mutex _mutex;
	std::condition_variable _ready, _drained;
	std::list<Record> _queue;
	Stats _stats;
	const size_t _limit;
	Sink _sink;
	std::atomic_bool _stop{false};
	int _output = -1;
	std::thread _worker;
	void _run();
	bool _write(const std::string &line);
};

AsyncLog &serverLog();
AsyncLog &serverDebugLog();

inline std::string escapeLogField(const std::string &value)
{
	std::string escaped;
	for (unsigned char byte : value) {
		if (byte < 0x20 || byte == 0x7f || byte == '\\') {
			const char digits[]="0123456789abcdef";
			escaped += "\\x";
			escaped += digits[byte>>4];
			escaped += digits[byte&15];
		} else {
			escaped += static_cast<char>(byte);
		}
	}
	return escaped;
}

// Formatting is local; only the completed record is handed to the writer.
class ServerLogLine {
public:
	explicit ServerLogLine(AsyncLog::Priority priority, bool debug = false) : _priority(priority), _debug(debug) {}
	ServerLogLine(const ServerLogLine &) = delete;
	~ServerLogLine() {
		const auto record = _stream.str();
		if (_debug) serverDebugLog().push(record, _priority);
		else {
			serverLog().push(record, _priority);
#ifdef _DEBUG
			serverDebugLog().push(record, _priority);
#endif
		}
	}
	template<class T> ServerLogLine &operator<<(const T &value) { _stream << value; return *this; }
	ServerLogLine &operator<<(std::ostream &(*manipulator)(std::ostream &)) { manipulator(_stream); return *this; }
private:
	AsyncLog::Priority _priority;
	bool _debug;
	std::ostringstream _stream;
};

inline ServerLogLine logLine(AsyncLog::Priority priority = AsyncLog::Priority::Normal) { return ServerLogLine(priority); }
inline ServerLogLine debugLogLine() { return ServerLogLine(AsyncLog::Priority::Normal, true); }

#endif

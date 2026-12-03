#include "AsyncLog.hpp"
#include <algorithm>
#include <iostream>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <iomanip>
#include <memory>
#ifdef _WIN32
#include <process.h>
#endif
#ifndef _WIN32
#include <cerrno>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <unistd.h>
#endif

AsyncLog::AsyncLog(Sink sink, size_t limit) : _limit(limit), _sink(std::move(sink))
{
#ifndef _WIN32
	// A fresh open file description avoids changing stdout's blocking flags.
	// APPEND also preserves redirected regular-file output from other writers.
	if (!_sink) _output = open("/proc/self/fd/1", O_WRONLY | O_NONBLOCK | O_APPEND | O_CLOEXEC | O_NOCTTY);
#endif
	_worker = std::thread(&AsyncLog::_run, this);
}

AsyncLog::~AsyncLog()
{
	flush(std::chrono::seconds(1));
	_stop.store(true);
	_ready.notify_all();
	_worker.join();
#ifndef _WIN32
	if (_output >= 0) close(_output);
#endif
}

bool AsyncLog::push(std::string line, Priority priority, Finalize finalize, size_t extraBytes)
{
	if (line.empty()) return true;
	if (line.back() != '\n') line += '\n';
	// Preserve both existing moderation paths without changing the record text.
	if (line.find("[REPORT]") != std::string::npos || line.find("*report") != std::string::npos) priority = Priority::Critical;
	std::lock_guard<std::mutex> lock(_mutex);
	auto rejected = [&] { if (priority == Priority::Critical) ++_stats.droppedCritical; else ++_stats.droppedNormal; return false; };
	if (_stop.load() || line.size() > 16 * 1024 || line.size() > _limit || extraBytes > _limit-line.size()) return rejected();
	const size_t bytes=line.size()+extraBytes;
	const size_t cap = priority == Priority::Critical ? _limit : _limit - _limit / 4;
	const size_t records = priority == Priority::Critical ? 4096 : 3072;
	if (bytes > cap) return rejected();
	if (priority == Priority::Critical) {
		for (auto it = _queue.begin(); it != _queue.end() && (_stats.queuedBytes > cap - bytes || _queue.size() >= records);) {
			if (it->priority == Priority::Normal) {
				_stats.queuedBytes -= it->bytes; ++_stats.droppedNormal; it = _queue.erase(it);
			} else ++it;
		}
	}
	if (_stats.queuedBytes > cap - bytes || _queue.size() >= records) return rejected();
	_queue.push_back({std::move(line), priority, std::move(finalize), bytes});
	_stats.queuedBytes += bytes;
	_ready.notify_one();
	return true;
}

AsyncLog::Stats AsyncLog::stats() const
{
	std::lock_guard<std::mutex> lock(_mutex);
	auto result = _stats; result.queuedRecords = _queue.size(); return result;
}

bool AsyncLog::flush(std::chrono::milliseconds timeout)
{
	std::unique_lock<std::mutex> lock(_mutex);
	return _drained.wait_for(lock, timeout, [&] { return _queue.empty() && _stats.inFlightBytes == 0; });
}

bool AsyncLog::_write(const std::string &line)
{
	if (_sink) return _sink(line); // Test sinks must provide their own bounded shutdown.
#ifdef _WIN32
	std::cout.write(line.data(), line.size()); std::cout.flush(); return !!std::cout;
#else
	if (_output < 0) return false;
	size_t offset = 0;
	while (offset < line.size() && !_stop.load()) {
		const auto count = write(_output, line.data() + offset, line.size() - offset);
		if (count > 0) { offset += static_cast<size_t>(count); continue; }
		if (count < 0 && errno == EINTR) continue;
		if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
			pollfd descriptor{_output, POLLOUT, 0};
			poll(&descriptor, 1, 100); continue;
		}
		return false;
	}
	return offset == line.size();
#endif
}

void AsyncLog::_run()
{
#ifndef _WIN32
	// A closed log pipe must not terminate the lobby via SIGPIPE.
	sigset_t signals; sigemptyset(&signals); sigaddset(&signals, SIGPIPE);
	pthread_sigmask(SIG_BLOCK, &signals, nullptr);
#endif
	uint64_t lastNormal = 0, lastCritical = 0, lastFailures = 0;
	auto lastSummary = std::chrono::steady_clock::time_point{};
	while (true) {
		Record record;
		{
			std::unique_lock<std::mutex> lock(_mutex);
			_ready.wait(lock, [&] { return _stop.load() || !_queue.empty(); });
			if (_stop.load()) {
				for (const auto &remaining : _queue)
					if (remaining.priority == Priority::Critical) ++_stats.droppedCritical; else ++_stats.droppedNormal;
				_queue.clear(); _stats.queuedBytes = 0; _drained.notify_all(); break;
			}
			record = std::move(_queue.front()); _queue.pop_front();
			_stats.queuedBytes -= record.bytes; _stats.inFlightBytes = record.bytes;
		}
		if (record.finalize) {
			try { record.finalize(record.text); } catch (...) {}
		}
		bool success = false;
		try { success = _write(record.text); } catch (...) {}
		Stats snapshot;
		{
			std::lock_guard<std::mutex> lock(_mutex);
			if (success) ++_stats.written;
			else {
				++_stats.sinkFailures;
				if (record.priority == Priority::Critical) ++_stats.droppedCritical; else ++_stats.droppedNormal;
			}
			snapshot = _stats;
		}
		if (success && std::chrono::steady_clock::now() - lastSummary >= std::chrono::seconds(5) &&
			(snapshot.droppedNormal != lastNormal || snapshot.droppedCritical != lastCritical || snapshot.sinkFailures != lastFailures)) {
			try {
				_write("[log-overload] normalDropped=" + std::to_string(snapshot.droppedNormal) +
					" criticalDropped=" + std::to_string(snapshot.droppedCritical) + " sinkFailures=" + std::to_string(snapshot.sinkFailures) + "\n");
			} catch (...) {}
			lastNormal = snapshot.droppedNormal; lastCritical = snapshot.droppedCritical; lastFailures = snapshot.sinkFailures;
			lastSummary = std::chrono::steady_clock::now();
		}
		{
			std::lock_guard<std::mutex> lock(_mutex);
			_stats.inFlightBytes = 0;
			if (_queue.empty()) _drained.notify_all();
		}
	}
}

AsyncLog &serverLog() { static AsyncLog logger; return logger; }

namespace {
	// Used exclusively by the debug writer, never by network/state callbacks.
	struct DebugFile {
		std::string path;
		FILE *file = nullptr;
		size_t bytes = 0;
		DebugFile() {
			const auto configured = std::getenv("SOKULOBBIES_DEBUG_LOG");
#ifdef _WIN32
			const auto pid = _getpid();
#else
			const auto pid = getpid();
#endif
			path = configured && *configured ? configured : "server-debug-" + std::to_string(pid) + ".log";
			file = std::fopen(path.c_str(), "ab");
			if (file) {
				std::fseek(file, 0, SEEK_END);
				const auto length = std::ftell(file);
				if (length > 0) bytes = static_cast<size_t>(length);
			}
			std::cerr << "[debug-log] " << path << (file ? " (64 MiB rotation, one backup)" : " OPEN FAILED") << std::endl;
		}
		~DebugFile() { if (file) std::fclose(file); }
		bool write(const std::string &line) {
			if (!file) return false;
			const auto now = std::chrono::system_clock::now();
			const auto time = std::chrono::system_clock::to_time_t(now);
			std::tm calendar{};
#ifdef _WIN32
			localtime_s(&calendar, &time);
#else
			localtime_r(&time, &calendar);
#endif
			std::ostringstream text;
			text << std::put_time(&calendar, "%Y-%m-%d %H:%M:%S") << '.' << std::setfill('0') << std::setw(3)
				<< std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()).count() % 1000
				<< ' ' << line;
			const auto record = text.str();
			if (bytes + record.size() > 64 * 1024 * 1024) {
				std::fclose(file); file = nullptr;
				const auto backup = path + ".1";
#ifdef _WIN32
				std::remove(backup.c_str());
#endif
				if (std::rename(path.c_str(), backup.c_str()) != 0) return false;
				file = std::fopen(path.c_str(), "ab"); bytes = 0;
				if (!file) return false;
			}
			const bool written = std::fwrite(record.data(), 1, record.size(), file) == record.size();
			bytes += record.size();
			return std::fflush(file) == 0 && written;
		}
	};
}

AsyncLog &serverDebugLog() {
	static auto file = std::make_shared<DebugFile>();
	static AsyncLog logger([sink = file](const std::string &line) { return sink->write(line); });
	return logger;
}

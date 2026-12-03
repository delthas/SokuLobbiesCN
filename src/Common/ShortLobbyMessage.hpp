#pragma once

#include "Packet.hpp"
#include <algorithm>
#include <cstring>
#include <vector>

namespace Lobbies {
constexpr size_t MESSAGE_HEADER_BYTES = sizeof(PacketMessage) - sizeof(PacketMessage::message);
constexpr size_t SHORT_MESSAGE_HEADER_BYTES = MESSAGE_HEADER_BYTES + 2;
constexpr size_t MAX_SHORT_MESSAGE_TEXT = sizeof(PacketMessage) - SHORT_MESSAGE_HEADER_BYTES - 1;

inline std::vector<char> shortenLobbyMessage(const char *frame, size_t size)
{
	if (size != sizeof(PacketMessage) || static_cast<uint8_t>(frame[0]) != OPCODE_MESSAGE)
		return {};
	const auto text = frame + MESSAGE_HEADER_BYTES;
	const auto length = static_cast<size_t>(std::find(text, frame + size, '\0') - text);
	if (length > MAX_SHORT_MESSAGE_TEXT)
		return {};
	std::vector<char> result(SHORT_MESSAGE_HEADER_BYTES + length);
	std::memcpy(result.data(), frame, MESSAGE_HEADER_BYTES);
	result[0] = OPCODE_SHORT_MESSAGE;
	result[MESSAGE_HEADER_BYTES] = static_cast<char>(length & 255);
	result[MESSAGE_HEADER_BYTES + 1] = static_cast<char>(length >> 8);
	std::memcpy(result.data() + SHORT_MESSAGE_HEADER_BYTES, text, length);
	return result;
}

// Call after checking that the header is present.
inline size_t shortLobbyMessageTextSize(const char *frame)
{
	return static_cast<uint8_t>(frame[MESSAGE_HEADER_BYTES]) |
		(static_cast<size_t>(static_cast<uint8_t>(frame[MESSAGE_HEADER_BYTES + 1])) << 8);
}

inline void expandLobbyMessage(Packet &packet, const char *frame, size_t length)
{
	auto dest = reinterpret_cast<char *>(&packet);
	std::memset(dest, 0, sizeof(PacketMessage));
	std::memcpy(dest, frame, MESSAGE_HEADER_BYTES);
	dest[0] = OPCODE_MESSAGE;
	std::memcpy(dest + MESSAGE_HEADER_BYTES, frame + SHORT_MESSAGE_HEADER_BYTES, length);
}
}

#pragma once

#include <charconv>
#include <cstdint>
#include <string>
#include <string_view>

namespace OpponentChat {
constexpr int32_t Channel = INT32_MIN + 734;
constexpr std::string_view Capability = "/__oppchatcap";

inline std::string encode(uint32_t id, const std::string &name)
{
    return std::to_string(id) + "\t" + name;
}

inline bool decode(std::string_view text, uint32_t &id, std::string &name)
{
    const auto separator = text.find('\t');
    if (separator == text.npos || separator == 0 || text.size() - separator < 2 || text.size() - separator > 65)
        return false;
    uint32_t value = 0;
    const auto end = text.data() + separator;
    const auto result = std::from_chars(text.data(), end, value);
    if (result.ec != std::errc{} || result.ptr != end || !value)
        return false;
    id = value;
    name = text.substr(separator + 1);
    return true;
}
}

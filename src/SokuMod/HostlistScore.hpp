#ifndef SOKULOBBIES_HOSTLIST_SCORE_HPP
#define SOKULOBBIES_HOSTLIST_SCORE_HPP
#include <string>
#include "nlohmann/json.hpp"

inline std::wstring hostlistScoreSeparator(const nlohmann::json &entry)
{
    const auto available = entry.find("score_available");
    if (available == entry.end() || !available->is_boolean() || !available->get<bool>()) return L"|";
    const auto left = entry.find("host_score"), right = entry.find("client_score");
    if (left == entry.end() || right == entry.end() || !left->is_number_integer() || !right->is_number_integer()) return L"|";
    const auto a = left->get<double>(), b = right->get<double>();
    if (a < 0 || b < 0 || a > 65535 || b > 65535) return L"|";
    return L" " + std::to_wstring(static_cast<unsigned>(a)) + L":" + std::to_wstring(static_cast<unsigned>(b)) + L" ";
}
#endif

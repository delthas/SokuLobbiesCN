#pragma once
#include <optional>
#include <string>
#include <utility>
#include "nlohmann/json.hpp"
#include "SpectatorEndpoint.hpp"

inline std::optional<std::pair<std::string, unsigned short>> findSpectatorMatch(
    const nlohmann::json &entries, const std::string &first, const std::string &second)
{
    if (!entries.is_array() || entries.size() > 4096 || first.empty() || second.empty()) return {};
    std::optional<std::pair<std::string, unsigned short>> result;
    for (const auto &entry : entries) {
        if (!entry.is_object()) continue;
        auto text = [&](const char *key) {
            auto value = entry.find(key);
            return value != entry.end() && value->is_string() ? value->get<std::string>() : std::string{};
        };
        auto yes = [&](const char *key) {
            auto value = entry.find(key);
            return value != entry.end() && value->is_boolean() && value->get<bool>();
        };
        if (!yes("started") || !yes("spectatable")) continue;
        auto host = text("host_name"), client = text("client_name");
        if (!((host == first && client == second) || (host == second && client == first))) continue;
        auto address = text("ip"); auto colon = address.rfind(':'); unsigned port;
        if (colon == std::string::npos || !SpectatorEndpoint::ipv4(address.substr(0, colon)) ||
            !SpectatorEndpoint::number(address.substr(colon + 1), port, 65535) || !port) continue;
        auto candidate = std::make_pair(address.substr(0, colon), static_cast<unsigned short>(port));
        if (result && *result != candidate) return {}; // Same names in different matches: do not guess.
        result = candidate;
    }
    return result;
}

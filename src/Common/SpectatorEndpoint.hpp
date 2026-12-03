#ifndef SOKULOBBIES_SPECTATOR_ENDPOINT_HPP
#define SOKULOBBIES_SPECTATOR_ENDPOINT_HPP

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

// Optional extension carried inside the unchanged PacketMessage layout.
namespace SpectatorEndpoint {
struct Report {
    bool present = false, allowed = true;
    std::string ipv4, ipv6;
    uint16_t port = 0, port6 = 0;
};
inline bool control(std::string_view text) {
    return text == "/__speccap" || text.substr(0, 10) == "/__specip ";
}
inline bool number(std::string_view text, unsigned &value, unsigned maximum) {
    if (text.empty() || text.size() > 10) return false;
    uint64_t result = 0;
    for (char c : text) {
        if (c < '0' || c > '9') return false;
        result = result * 10 + c - '0';
        if (result > maximum) return false;
    }
    value = static_cast<unsigned>(result); return true;
}
inline bool ipv4(std::string_view text) {
    unsigned parts = 0;
    while (!text.empty()) {
        auto dot = text.find('.'); auto piece = text.substr(0, dot); unsigned value;
        if (piece.size() > 3 || !number(piece, value, 255)) return false;
        ++parts;
        if (dot == std::string_view::npos) return parts == 4;
        text.remove_prefix(dot + 1);
    }
    return false;
}
inline bool ipv6(std::string_view text) {
    if (text.empty() || text.size() > 39) return false;
    if ((text.front() == ':' && text.substr(0, 2) != "::") ||
        (text.back() == ':' && text.substr(text.size() - 2) != "::")) return false;
    auto compression = text.find("::");
    if (compression != std::string_view::npos && text.find("::", compression + 2) != std::string_view::npos) return false;
    unsigned groups = 0;
    for (size_t i = 0; i < text.size();) {
        if (text[i] == ':') {
            if ((i == 0 || i + 1 == text.size()) && compression == std::string_view::npos) return false;
            ++i; continue;
        }
        unsigned digits = 0;
        while (i < text.size() && text[i] != ':') {
            char c = text[i++];
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F')) || ++digits > 4) return false;
        }
        ++groups;
    }
    if (text.find(":::") != std::string_view::npos) return false;
    return compression == std::string_view::npos ? groups == 8 : groups < 8;
}
// __specip <server-issued-match-token> <allowed> <v4|-> <port> <v6|-> <port6>
inline bool parse(const std::vector<std::string> &args, Report &report) {
    if (args.size() != 7 || (args[2] != "0" && args[2] != "1")) return false;
    unsigned port, port6;
    if (!number(args[4], port, 65535) || !number(args[6], port6, 65535)) return false;
    if ((args[3] == "-" ? port != 0 : !port || !ipv4(args[3])) ||
        (args[5] == "-" ? port6 != 0 : !port6 || !ipv6(args[5]))) return false;
    report = {true, args[2] == "1", args[3] == "-" ? "" : args[3],
              args[5] == "-" ? "" : args[5], static_cast<uint16_t>(port), static_cast<uint16_t>(port6)};
    return true;
}
}
#endif

#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <iphlpapi.h>
#include <windivert.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {
constexpr char magic[] = "SLUDP1";
constexpr unsigned short sidecarPort = 10800;
constexpr size_t headerSize = 19;
constexpr size_t maxPayload = 4096;
using Clock = std::chrono::steady_clock;

struct Config {
    std::string host;
    unsigned short port = 1080;
    std::string user;
    std::string password;
    unsigned long relayTarget = 0;
} config;

struct Route {
    unsigned long localIp = 0;
    unsigned short localPort = 0;
    WINDIVERT_ADDRESS address{};
    Clock::time_point updated;
};

DWORD gamePid = 0;
HANDLE gameProcess = nullptr;
HANDLE stopEvent = nullptr;
HANDLE readyEvent = nullptr;
HANDLE networkHandle = INVALID_HANDLE_VALUE;
HANDLE flowHandle = INVALID_HANDLE_VALUE;
SOCKET control = INVALID_SOCKET;
SOCKET udpSocket = INVALID_SOCKET;
sockaddr_in socksRelay{};
std::atomic<bool> running{true};
std::atomic<unsigned long long> sent{0}, received{0}, dropped{0};
std::mutex routesMutex;
std::mutex logMutex;
std::unordered_map<unsigned, Route> routes;
std::unordered_set<unsigned short> gamePorts;
FILE *logFile = nullptr;

void log(const char *message)
{
    std::lock_guard<std::mutex> lock(logMutex);
    if (!logFile)
        return;
    SYSTEMTIME now{};
    GetLocalTime(&now);
    fprintf(logFile, "[%02u:%02u:%02u] %s\n", now.wHour, now.wMinute, now.wSecond, message);
    fflush(logFile);
}

bool recvExact(SOCKET socket, void *dst, size_t length)
{
    auto *out = static_cast<char *>(dst);
    while (length) {
        int count = recv(socket, out, static_cast<int>(length), 0);
        if (count <= 0)
            return false;
        out += count;
        length -= count;
    }
    return true;
}

bool sendExact(SOCKET socket, const void *src, size_t length)
{
    auto *data = static_cast<const char *>(src);
    while (length) {
        int count = send(socket, data, static_cast<int>(length), 0);
        if (count <= 0)
            return false;
        data += count;
        length -= count;
    }
    return true;
}

void loadConfig(const char *path)
{
    char value[512]{};
    GetPrivateProfileStringA("Proxy", "Host", "", value, sizeof(value), path);
    config.host = value;
    config.port = static_cast<unsigned short>(GetPrivateProfileIntA("Proxy", "Port", 1080, path));
    GetPrivateProfileStringA("Proxy", "Username", "", value, sizeof(value), path);
    config.user = value;
    GetPrivateProfileStringA("Proxy", "Password", "", value, sizeof(value), path);
    config.password = value;
    GetPrivateProfileStringA("Proxy", "RelayTargetIP", "10.0.8.10", value, sizeof(value), path);
    config.relayTarget = inet_addr(value);
}

bool connectSocks()
{
    if (config.host.empty() || config.user.empty() || config.password.empty() ||
        config.user.size() > 255 || config.password.size() > 255 ||
        config.relayTarget == INADDR_NONE)
        return log("SOCKS5 configuration invalid"), false;
    addrinfo hints{};
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    addrinfo *addresses = nullptr;
    auto port = std::to_string(config.port);
    if (getaddrinfo(config.host.c_str(), port.c_str(), &hints, &addresses) != 0)
        return log("SOCKS5 lookup failed"), false;
    for (auto *item = addresses; item; item = item->ai_next) {
        control = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (control == INVALID_SOCKET)
            continue;
        DWORD timeout = 3000;
        setsockopt(control, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<char *>(&timeout), sizeof(timeout));
        setsockopt(control, SOL_SOCKET, SO_SNDTIMEO, reinterpret_cast<char *>(&timeout), sizeof(timeout));
        if (connect(control, item->ai_addr, static_cast<int>(item->ai_addrlen)) == 0)
            break;
        closesocket(control);
        control = INVALID_SOCKET;
    }
    freeaddrinfo(addresses);
    if (control == INVALID_SOCKET)
        return log("SOCKS5 TCP connect failed"), false;
    const unsigned char hello[]{5, 1, 2};
    unsigned char reply[4]{};
    if (!sendExact(control, hello, sizeof(hello)) || !recvExact(control, reply, 2) ||
        reply[0] != 5 || reply[1] != 2)
        return log("SOCKS5 auth method rejected"), false;
    std::vector<unsigned char> auth{1, static_cast<unsigned char>(config.user.size())};
    auth.insert(auth.end(), config.user.begin(), config.user.end());
    auth.push_back(static_cast<unsigned char>(config.password.size()));
    auth.insert(auth.end(), config.password.begin(), config.password.end());
    if (!sendExact(control, auth.data(), auth.size()) || !recvExact(control, reply, 2) ||
        reply[0] != 1 || reply[1] != 0)
        return log("SOCKS5 credentials rejected"), false;
    const unsigned char associate[]{5, 3, 0, 1, 0, 0, 0, 0, 0, 0};
    if (!sendExact(control, associate, sizeof(associate)) || !recvExact(control, reply, 4) ||
        reply[0] != 5 || reply[1] != 0 || reply[3] != 1)
        return log("SOCKS5 UDP ASSOCIATE rejected"), false;
    unsigned char endpoint[6]{};
    if (!recvExact(control, endpoint, sizeof(endpoint)))
        return log("SOCKS5 relay endpoint missing"), false;
    socksRelay.sin_family = AF_INET;
    memcpy(&socksRelay.sin_port, endpoint + 4, 2);
    sockaddr_in peer{};
    int peerLength = sizeof(peer);
    if (getpeername(control, reinterpret_cast<sockaddr *>(&peer), &peerLength) != 0)
        return false;
    socksRelay.sin_addr = peer.sin_addr; // Dante advertises a private cloud address.
    udpSocket = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (udpSocket == INVALID_SOCKET)
        return false;
    DWORD timeout = 1000;
    setsockopt(udpSocket, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<char *>(&timeout), sizeof(timeout));
    sockaddr_in local{};
    local.sin_family = AF_INET;
    if (bind(udpSocket, reinterpret_cast<sockaddr *>(&local), sizeof(local)) != 0)
        return false;
    log("Authenticated SOCKS5 UDP association established");
    return true;
}

void putU16(std::vector<unsigned char> &buffer, unsigned short value)
{
    buffer.push_back(static_cast<unsigned char>(value >> 8));
    buffer.push_back(static_cast<unsigned char>(value));
}

void putU32(std::vector<unsigned char> &buffer, unsigned value)
{
    buffer.push_back(static_cast<unsigned char>(value >> 24));
    buffer.push_back(static_cast<unsigned char>(value >> 16));
    buffer.push_back(static_cast<unsigned char>(value >> 8));
    buffer.push_back(static_cast<unsigned char>(value));
}

unsigned getU32(const unsigned char *data)
{
    return (unsigned(data[0]) << 24) | (unsigned(data[1]) << 16) |
           (unsigned(data[2]) << 8) | unsigned(data[3]);
}

bool sendToSidecar(unsigned socketId, const sockaddr_in &target, const void *payload, unsigned payloadSize)
{
    if (payloadSize > maxPayload)
        return false;
    std::vector<unsigned char> packet;
    packet.reserve(10 + headerSize + payloadSize);
    packet.insert(packet.end(), {0, 0, 0, 1});
    auto *ip = reinterpret_cast<const unsigned char *>(&config.relayTarget);
    packet.insert(packet.end(), ip, ip + 4);
    putU16(packet, sidecarPort);
    packet.insert(packet.end(), magic, magic + 6);
    packet.push_back(1);
    putU32(packet, socketId);
    ip = reinterpret_cast<const unsigned char *>(&target.sin_addr.s_addr);
    packet.insert(packet.end(), ip, ip + 4);
    putU16(packet, ntohs(target.sin_port));
    putU16(packet, static_cast<unsigned short>(payloadSize));
    auto *bytes = static_cast<const unsigned char *>(payload);
    packet.insert(packet.end(), bytes, bytes + payloadSize);
    return sendto(udpSocket, reinterpret_cast<const char *>(packet.data()),
        static_cast<int>(packet.size()), 0, reinterpret_cast<sockaddr *>(&socksRelay),
        sizeof(socksRelay)) == static_cast<int>(packet.size());
}

void refreshGamePorts()
{
    DWORD size = 0;
    GetExtendedUdpTable(nullptr, &size, FALSE, AF_INET, UDP_TABLE_OWNER_PID, 0);
    if (!size)
        return;
    std::vector<unsigned char> buffer(size);
    if (GetExtendedUdpTable(buffer.data(), &size, FALSE, AF_INET, UDP_TABLE_OWNER_PID, 0) != NO_ERROR)
        return;
    auto *table = reinterpret_cast<PMIB_UDPTABLE_OWNER_PID>(buffer.data());
    std::lock_guard<std::mutex> lock(routesMutex);
    for (DWORD i = 0; i < table->dwNumEntries; i++)
        if (table->table[i].dwOwningPid == gamePid)
            gamePorts.insert(ntohs(static_cast<unsigned short>(table->table[i].dwLocalPort)));
}

bool belongsToGame(unsigned short port)
{
    {
        std::lock_guard<std::mutex> lock(routesMutex);
        if (gamePorts.count(port))
            return true;
    }
    refreshGamePorts();
    std::lock_guard<std::mutex> lock(routesMutex);
    return gamePorts.count(port) != 0;
}

void flowLoop()
{
    WINDIVERT_ADDRESS address{};
    while (running) {
        if (!WinDivertRecv(flowHandle, nullptr, 0, nullptr, &address))
            break;
        if (address.Flow.ProcessId != gamePid || address.Flow.Protocol != IPPROTO_UDP)
            continue;
        std::lock_guard<std::mutex> lock(routesMutex);
        gamePorts.insert(address.Flow.LocalPort);
        gamePorts.insert(ntohs(address.Flow.LocalPort)); // tolerate API byte-order differences
    }
}

void packetLoop()
{
    std::vector<unsigned char> packet(65535);
    while (running) {
        WINDIVERT_ADDRESS address{};
        UINT packetLength = 0;
        if (!WinDivertRecv(networkHandle, packet.data(), static_cast<UINT>(packet.size()),
                           &packetLength, &address))
            break;
        PWINDIVERT_IPHDR ip = nullptr;
        PWINDIVERT_IPV6HDR ipv6 = nullptr;
        PWINDIVERT_UDPHDR udp = nullptr;
        void *payload = nullptr;
        UINT payloadLength = 0;
        if (!WinDivertHelperParsePacket(packet.data(), packetLength, &ip, &ipv6, nullptr,
            nullptr, nullptr, nullptr, &udp, &payload, &payloadLength, nullptr, nullptr) || !udp) {
            WinDivertSend(networkHandle, packet.data(), packetLength, nullptr, &address);
            continue;
        }
        auto localPort = ntohs(udp->SrcPort);
        if (!belongsToGame(localPort)) {
            WinDivertSend(networkHandle, packet.data(), packetLength, nullptr, &address);
            continue;
        }
        if (!ip || payloadLength > maxPayload) {
            dropped++; // IPv6 is fail-closed until the server has public IPv6.
            continue;
        }
        unsigned socketId = localPort;
        Route route{};
        route.localIp = ip->SrcAddr;
        route.localPort = udp->SrcPort;
        route.address = address;
        route.updated = Clock::now();
        sockaddr_in target{};
        target.sin_family = AF_INET;
        target.sin_addr.s_addr = ip->DstAddr;
        target.sin_port = udp->DstPort;
        DWORD interfaceIndex = 0;
        if (GetBestInterfaceEx(reinterpret_cast<sockaddr *>(&target), &interfaceIndex) != NO_ERROR) {
            dropped++;
            continue;
        }
        route.address.Network.IfIdx = interfaceIndex;
        route.address.Network.SubIfIdx = 0;
        {
            std::lock_guard<std::mutex> lock(routesMutex);
            routes[socketId] = route;
        }
        if (sendToSidecar(socketId, target, payload, payloadLength))
            sent++;
        else
            dropped++;
        // The original packet is intentionally not reinjected.
    }
}

void relayLoop()
{
    std::vector<unsigned char> frame(10 + headerSize + maxPayload + 1);
    while (running) {
        sockaddr_in source{};
        int sourceLength = sizeof(source);
        int count = recvfrom(udpSocket, reinterpret_cast<char *>(frame.data()),
            static_cast<int>(frame.size()), 0, reinterpret_cast<sockaddr *>(&source), &sourceLength);
        if (count < static_cast<int>(10 + headerSize))
            continue;
        if (source.sin_addr.s_addr != socksRelay.sin_addr.s_addr ||
            source.sin_port != socksRelay.sin_port ||
            frame[0] || frame[1] || frame[2] || frame[3] != 1 ||
            memcmp(frame.data() + 4, &config.relayTarget, 4) != 0 ||
            (unsigned(frame[8]) << 8 | frame[9]) != sidecarPort)
            continue;
        const auto *data = frame.data() + 10;
        const unsigned length = static_cast<unsigned>(count - 10);
        if (memcmp(data, magic, 6) != 0 || data[6] != 2)
            continue;
        auto socketId = getU32(data + 7);
        unsigned short peerPort = (unsigned(data[15]) << 8) | data[16];
        unsigned payloadLength = (unsigned(data[17]) << 8) | data[18];
        if (length != headerSize + payloadLength || payloadLength > maxPayload)
            continue;
        Route route{};
        {
            std::lock_guard<std::mutex> lock(routesMutex);
            auto it = routes.find(socketId);
            if (it == routes.end())
                continue;
            route = it->second;
        }
        std::vector<unsigned char> ipPacket(20 + 8 + payloadLength);
        auto *ip = reinterpret_cast<WINDIVERT_IPHDR *>(ipPacket.data());
        ip->Version = 4;
        ip->HdrLength = 5;
        ip->Length = htons(static_cast<unsigned short>(ipPacket.size()));
        ip->TTL = 64;
        ip->Protocol = IPPROTO_UDP;
        memcpy(&ip->SrcAddr, data + 11, 4);
        ip->DstAddr = route.localIp;
        auto *udp = reinterpret_cast<WINDIVERT_UDPHDR *>(ipPacket.data() + 20);
        udp->SrcPort = htons(peerPort);
        udp->DstPort = route.localPort;
        udp->Length = htons(static_cast<unsigned short>(8 + payloadLength));
        memcpy(ipPacket.data() + 28, data + headerSize, payloadLength);
        WINDIVERT_ADDRESS address = route.address;
        address.Outbound = 0;
        address.Impostor = 1;
        address.IPChecksum = 0;
        address.UDPChecksum = 0;
        WinDivertHelperCalcChecksums(ipPacket.data(), static_cast<UINT>(ipPacket.size()), &address, 0);
        if (WinDivertSend(networkHandle, ipPacket.data(), static_cast<UINT>(ipPacket.size()),
                          nullptr, &address))
            received++;
        else
            dropped++;
    }
}

void cleanup()
{
    running = false;
    if (networkHandle != INVALID_HANDLE_VALUE)
        WinDivertClose(networkHandle);
    if (flowHandle != INVALID_HANDLE_VALUE)
        WinDivertClose(flowHandle);
    if (udpSocket != INVALID_SOCKET)
        closesocket(udpSocket);
    if (control != INVALID_SOCKET)
        closesocket(control);
    if (gameProcess)
        CloseHandle(gameProcess);
    if (stopEvent)
        CloseHandle(stopEvent);
    if (readyEvent)
        CloseHandle(readyEvent);
    WSACleanup();
}
}

int main(int argc, char **argv)
{
    if (argc != 5)
        return 2;
    gamePid = strtoul(argv[1], nullptr, 10);
    stopEvent = OpenEventA(SYNCHRONIZE, FALSE, argv[3]);
    readyEvent = OpenEventA(EVENT_MODIFY_STATE, FALSE, argv[4]);
    gameProcess = OpenProcess(SYNCHRONIZE, FALSE, gamePid);
    if (!gamePid || !stopEvent || !readyEvent || !gameProcess)
        return 3;
    char exe[MAX_PATH]{};
    GetModuleFileNameA(nullptr, exe, MAX_PATH);
    auto *slash = strrchr(exe, '\\');
    if (slash)
        strcpy_s(slash + 1, MAX_PATH - (slash + 1 - exe), "SokuUdpProxyHelper.log");
    fopen_s(&logFile, exe, "a");
    log("Helper starting");
    WSADATA wsa{};
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0)
        return 4;
    loadConfig(argv[2]);
    if (!connectSocks()) {
        cleanup();
        return 5;
    }
    flowHandle = WinDivertOpen("udp", WINDIVERT_LAYER_FLOW, 1,
        WINDIVERT_FLAG_SNIFF | WINDIVERT_FLAG_RECV_ONLY);
    if (flowHandle == INVALID_HANDLE_VALUE) {
        log("WinDivert FLOW open failed (administrator permission/driver?)");
        cleanup();
        return 6;
    }
    networkHandle = WinDivertOpen("outbound and udp and !loopback", WINDIVERT_LAYER_NETWORK, 0, 0);
    if (networkHandle == INVALID_HANDLE_VALUE) {
        log("WinDivert NETWORK open failed");
        cleanup();
        return 7;
    }
    refreshGamePorts();
    std::thread flow(flowLoop);
    std::thread network(packetLoop);
    std::thread relay(relayLoop);
    SetEvent(readyEvent);
    log("Proxy ready; all classified game UDP is diverted");
    HANDLE waits[]{stopEvent, gameProcess};
    auto lastReport = Clock::now();
    unsigned long long lastSent = 0, lastReceived = 0, lastDropped = 0;
    while (WaitForMultipleObjects(2, waits, FALSE, 1000) == WAIT_TIMEOUT) {
        if (Clock::now() - lastReport >= std::chrono::seconds(10) &&
            (sent != lastSent || received != lastReceived || dropped != lastDropped)) {
            char line[128]{};
            snprintf(line, sizeof(line), "sent=%llu received=%llu dropped=%llu",
                sent.load(), received.load(), dropped.load());
            log(line);
            lastSent = sent;
            lastReceived = received;
            lastDropped = dropped;
            lastReport = Clock::now();
        }
    }
    running = false;
    WinDivertClose(networkHandle);
    WinDivertClose(flowHandle);
    closesocket(udpSocket);
    network.join();
    flow.join();
    relay.join();
    networkHandle = flowHandle = INVALID_HANDLE_VALUE;
    udpSocket = INVALID_SOCKET;
    log("Helper stopped");
    cleanup();
    if (logFile)
        fclose(logFile);
    return 0;
}

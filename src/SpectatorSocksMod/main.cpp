#include <windows.h>
#include <shellapi.h>
#include <SokuLib.hpp>
#include <cstdio>
#include <cstring>
#include <string>

namespace {
enum class ProxyState { Off, Starting, On, Stopping, Failed };
ProxyState state = ProxyState::Off;
HWND window = nullptr;
HWND statusLabel = nullptr;
HWND toggleButton = nullptr;
HMODULE selfModule = nullptr;
HANDLE stopEvent = nullptr;
HANDLE readyEvent = nullptr;
HANDLE helperProcess = nullptr;
std::string moduleDir;
std::string stopName;
std::string readyName;

void showState(const char *detail = nullptr)
{
    if (!window)
        return;
    const char *label = "OFF";
    if (state == ProxyState::Starting) label = "STARTING (approve Windows UAC)";
    if (state == ProxyState::On) label = "ON: game UDP via server 10800";
    if (state == ProxyState::Stopping) label = "STOPPING";
    if (state == ProxyState::Failed) label = "FAILED (see SokuUdpProxyHelper.log)";
    std::string line = std::string("UDP proxy: ") + label;
    if (detail) line += std::string(" - ") + detail;
    SetWindowTextA(statusLabel, line.c_str());
    SetWindowTextA(toggleButton, state == ProxyState::On || state == ProxyState::Starting ?
        "Turn OFF" : "Turn ON");
    EnableWindow(toggleButton, state != ProxyState::Stopping);
}

void closeHandles()
{
    if (helperProcess) CloseHandle(helperProcess);
    if (stopEvent) CloseHandle(stopEvent);
    if (readyEvent) CloseHandle(readyEvent);
    helperProcess = stopEvent = readyEvent = nullptr;
}

void startProxy()
{
    closeHandles();
    auto pid = GetCurrentProcessId();
    stopName = "Local\\SokuUdpProxyStop_" + std::to_string(pid);
    readyName = "Local\\SokuUdpProxyReady_" + std::to_string(pid);
    stopEvent = CreateEventA(nullptr, TRUE, FALSE, stopName.c_str());
    readyEvent = CreateEventA(nullptr, TRUE, FALSE, readyName.c_str());
    if (!stopEvent || !readyEvent) {
        state = ProxyState::Failed;
        showState("could not create control events");
        closeHandles();
        return;
    }
    auto exe = moduleDir + "\\SokuUdpProxyHelper.exe";
    auto ini = moduleDir + "\\SokuSpectatorSocks.ini";
    auto arguments = std::to_string(pid) + " \"" + ini + "\" " + stopName + " " + readyName;
    SHELLEXECUTEINFOA launch{};
    launch.cbSize = sizeof(launch);
    launch.fMask = SEE_MASK_NOCLOSEPROCESS;
    launch.lpVerb = "runas";
    launch.lpFile = exe.c_str();
    launch.lpParameters = arguments.c_str();
    launch.lpDirectory = moduleDir.c_str();
    launch.nShow = SW_HIDE;
    if (!ShellExecuteExA(&launch)) {
        state = ProxyState::Failed;
        showState(GetLastError() == ERROR_CANCELLED ? "UAC was cancelled" : "could not launch helper");
        closeHandles();
        return;
    }
    helperProcess = launch.hProcess;
    state = ProxyState::Starting;
    showState();
}

void stopProxy()
{
    if (stopEvent)
        SetEvent(stopEvent);
    state = ProxyState::Stopping;
    showState();
}

LRESULT CALLBACK windowProc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam)
{
    if (message == WM_COMMAND && LOWORD(wparam) == 100) {
        if (state == ProxyState::On || state == ProxyState::Starting)
            stopProxy();
        else
            startProxy();
        return 0;
    }
    if (message == WM_TIMER) {
        if (state == ProxyState::Starting && readyEvent &&
            WaitForSingleObject(readyEvent, 0) == WAIT_OBJECT_0) {
            state = ProxyState::On;
            showState();
        }
        if (helperProcess && WaitForSingleObject(helperProcess, 0) == WAIT_OBJECT_0) {
            bool expected = state == ProxyState::Stopping;
            closeHandles();
            state = expected ? ProxyState::Off : ProxyState::Failed;
            showState();
        }
        return 0;
    }
    if (message == WM_CLOSE) {
        ShowWindow(hwnd, SW_MINIMIZE);
        return 0;
    }
    return DefWindowProcA(hwnd, message, wparam, lparam);
}

DWORD WINAPI uiThread(void *)
{
    WNDCLASSA klass{};
    klass.lpfnWndProc = windowProc;
    klass.hInstance = selfModule;
    klass.lpszClassName = "SokuUdpProxyWindow";
    klass.hCursor = LoadCursor(nullptr, IDC_ARROW);
    RegisterClassA(&klass);
    window = CreateWindowExA(0, klass.lpszClassName, "Soku UDP proxy",
        WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
        80, 80, 555, 165, nullptr, nullptr, klass.hInstance, nullptr);
    statusLabel = CreateWindowExA(0, "STATIC", "", WS_VISIBLE | WS_CHILD,
        14, 14, 525, 26, window, nullptr, klass.hInstance, nullptr);
    toggleButton = CreateWindowExA(0, "BUTTON", "Turn ON", WS_VISIBLE | WS_CHILD | BS_PUSHBUTTON,
        14, 48, 110, 33, window, reinterpret_cast<HMENU>(100), klass.hInstance, nullptr);
    CreateWindowExA(0, "STATIC", "Turn on before connecting. OFF restores the normal game network.",
        WS_VISIBLE | WS_CHILD, 140, 54, 390, 26, window, nullptr, klass.hInstance, nullptr);
    SetTimer(window, 1, 500, nullptr);
    showState();
    ShowWindow(window, SW_SHOW);
    MSG msg{};
    while (GetMessageA(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageA(&msg);
    }
    return 0;
}
}

extern "C" __declspec(dllexport) bool CheckVersion(const BYTE hash[16])
{
    return memcmp(SokuLib::targetHash, hash, 16) == 0;
}

extern "C" __declspec(dllexport) bool Initialize(HMODULE module, HMODULE)
{
    selfModule = module;
    char path[MAX_PATH]{};
    if (!GetModuleFileNameA(module, path, MAX_PATH))
        return false;
    moduleDir = path;
    auto separator = moduleDir.find_last_of("\\/");
    if (separator == std::string::npos)
        return false;
    moduleDir.resize(separator);
    auto thread = CreateThread(nullptr, 0, uiThread, nullptr, 0, nullptr);
    if (!thread)
        return false;
    CloseHandle(thread);
    return true;
}

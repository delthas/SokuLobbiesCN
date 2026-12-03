cmake_minimum_required(VERSION 3.17)
project(SokuUdpProxyHelper LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
if(NOT WINDIVERT_ROOT)
    message(FATAL_ERROR "Set WINDIVERT_ROOT to the official WinDivert 2.2.2-A package")
endif()
add_executable(SokuUdpProxyHelper helper.cpp)
target_include_directories(SokuUdpProxyHelper PRIVATE "${WINDIVERT_ROOT}/include")
target_link_libraries(SokuUdpProxyHelper PRIVATE
    "${WINDIVERT_ROOT}/x64/WinDivert.lib" ws2_32 iphlpapi)
add_custom_command(TARGET SokuUdpProxyHelper POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
        "${WINDIVERT_ROOT}/x64/WinDivert.dll" "$<TARGET_FILE_DIR:SokuUdpProxyHelper>"
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
        "${WINDIVERT_ROOT}/x64/WinDivert64.sys" "$<TARGET_FILE_DIR:SokuUdpProxyHelper>")

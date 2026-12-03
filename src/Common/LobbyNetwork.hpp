#pragma once
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <string>

namespace LobbyNetwork {
constexpr int32_t Channel = INT32_MIN + 733;
constexpr auto Capability = "/__netcap";
constexpr auto Pong = "/__netpong ";
constexpr char UdpCapability[] = "/__netudp";
constexpr std::size_t TokenSize = 32;
constexpr unsigned UdpAttempts = 3;
constexpr std::size_t DatagramSize = 1 + TokenSize + 20;

struct Quality {
    std::array<unsigned, 6> samples{};
    unsigned count=0, next=0;
    unsigned latestGrade=0;
    bool fresh=false;
    unsigned takeLatestGrade() { fresh=false; return latestGrade; }
    void add(unsigned ms)
    {
        auto sorted=samples;
        std::sort(sorted.begin(),sorted.begin()+count);
        const auto baseline=count ? sorted[(count-1)/2] : ms;
        const auto delta=ms>baseline ? ms-baseline : baseline-ms;
        latestGrade=ms>=3000 || delta>=30 ? 3 : delta>=10 ? 2 : 1;
        fresh=true;
        samples[next]=ms;
        next=(next+1)%samples.size();
        count=(std::min)(count+1,static_cast<unsigned>(samples.size()));
    }
    unsigned grade() const
    {
        if (!count) return 0;
        auto sorted=samples;
        std::sort(sorted.begin(),sorted.begin()+count);
        const auto spread=sorted[count-1]-sorted[0];
        return spread>=30 || sorted[count-1]>=3000 ? 3 : spread>=10 ? 2 : 1;
    }
};

struct DisplayGrade {
    using Clock = std::chrono::steady_clock;
    static constexpr auto Recovery = std::chrono::seconds(20);
    unsigned shown = 0;
    unsigned pendingWorse = 0;
    unsigned worstDuringRecovery = 0;
    Clock::time_point betterSince{}, worseAt{};

    unsigned confirmTimeout()
    {
        pendingWorse = 0;
        worstDuringRecovery = 0;
        return shown = 3;
    }

    unsigned update(unsigned observed, Clock::time_point now, unsigned sampleGrade)
    {
        if (!observed) {
            pendingWorse = 0;
            worstDuringRecovery = 0;
            return shown;
        }
        if (!shown) return shown = observed;
        if (pendingWorse && now-worseAt>std::chrono::seconds(10))
            pendingWorse=0;
        if (sampleGrade>shown) {
            worstDuringRecovery=0;
            if (pendingWorse) {
                shown=(std::min)(pendingWorse,sampleGrade);
                pendingWorse=0;
            } else {
                pendingWorse=sampleGrade;
                worseAt=now;
            }
        } else if (observed >= shown) {
            worstDuringRecovery=0;
        } else {
            if (!worstDuringRecovery) betterSince = now;
            worstDuringRecovery = (std::max)(worstDuringRecovery, observed);
            if (now - betterSince >= Recovery) {
                shown = worstDuringRecovery;
                worstDuringRecovery = 0;
                if (observed < shown) {
                    betterSince = now;
                    worstDuringRecovery = observed;
                }
            }
        }
        return shown;
    }
};
}

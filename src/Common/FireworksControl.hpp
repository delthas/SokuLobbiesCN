#pragma once
#include <cstdint>
#include <sstream>
#include <string>

namespace FireworksControl {
constexpr int32_t Channel = INT32_MIN + 732;
constexpr int MaxDurationSeconds = 24 * 3600;
struct State {
    uint64_t serial=0;
    int64_t start=0,end=0;
    bool active(int64_t now) const { return start>0 && now>=start && now<end; }
    std::string encode() const { return "FW1 "+std::to_string(serial)+" "+std::to_string(start)+" "+std::to_string(end); }
    static bool parse(const std::string &text,State &out) {
        if(text.size()>128 || text.find_first_of("-+")!=std::string::npos) return false;
        std::istringstream in(text); std::string version,extra; State value;
        if(!(in>>version>>value.serial>>value.start>>value.end) || version!="FW1" || in>>extra) return false;
        if(value.start<0 || value.end<0 || value.start>4102444800000LL || value.end>4102444800000LL) return false;
        if((value.start==0)!=(value.end==0) || (value.start && (value.end<=value.start || value.end-value.start>MaxDurationSeconds * 1000LL))) return false;
        out=value; return true;
    }
};
}

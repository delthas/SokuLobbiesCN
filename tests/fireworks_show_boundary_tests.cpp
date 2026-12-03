#ifdef NDEBUG
#undef NDEBUG
#endif
#include "RooftopFireworksSimulation.hpp"
#include <cassert>
#include <iostream>
#include <set>
#include "RooftopFireworksTimeline.hpp"
using namespace RooftopFX;
int main() {
 float shortest=1000.f,longest=0.f;
 unsigned shows=0,peak=0,grandBursts=0,grandSeed=0;
 std::set<int> types;
 for(unsigned seed=1;seed<=16;++seed) {
  Simulation sim(seed*2654435769u);
  bool sawLove=false,sawYear=false;
  bool active=false; unsigned start=0,bursts=0;
  for(unsigned tick=0;tick< SharedTimeline::kSegmentTicks;++tick) {
   sim.setWordEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-50)*60 && sim.wordShowsStarted()<1);
   sim.setYearEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-200)*60);
   sim.setWaveEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-120)*60);
   sim.setThemeEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-35)*60);
   sim.setGrandEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-12)*60);
   sim.setEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-8)*60);
   sim.step(1.f/60.f);
   if(sim.waveShowActive()&&!active)start=tick;
   if(sim.waveShowActive()&&sim.burstCount()!=bursts) types.insert(static_cast<int>(sim.lastBurstStyle()));
   if(sim.waveShowActive()&&sim.waveShots()>0&&sim.burstCount()!=bursts&&sim.lastBurstStyle()==BurstStyle::Yonshakudama) {
    ++grandBursts;if(!grandSeed)grandSeed=seed*2654435769u;
   }
   if(!sim.waveShowActive()&&active) {
    float duration=(tick-start)/60.f;
    shortest=(std::min)(shortest,duration);longest=(std::max)(longest,duration);++shows;
    assert(sim.waveShots()==sim.waveTarget());
   }
   active=sim.waveShowActive();bursts=sim.burstCount();
   sawLove=sawLove||sim.activeWordStyle()==BurstStyle::LoveMessage;
   sawYear=sawYear||sim.activeWordStyle()==BurstStyle::YearMessage;
   peak=(std::max)(peak,static_cast<unsigned>(sim.particles().size()));
   assert(sim.particles().size()<=1800&&sim.lights().size()<=4);
  }
  if(!sawLove||sawYear){std::cerr<<"missing word show in seed "<<seed<<"\n";return 1;}
  assert(sim.wordShowsStarted()==1);
  if(!sim.particles().empty()||!sim.lights().empty()) {
   std::cerr<<"unfinished segment seed "<<seed<<" particles "<<sim.particles().size()<<" wave "<<sim.waveShowActive()<<" word "<<sim.wordShowActive()<<std::endl;
   return 1;
  }
 }
 assert(shows>=8&&types.size()>=7&&grandBursts>0);
 std::cout<<"Grand sweep bursts "<<grandBursts<<"; preview seed "<<grandSeed<<"\n";
 std::cout<<"PASS: 16 UTC segments drain fully; "<<shows<<" shows, duration "<<shortest<<".."<<longest<<" seconds; "<<types.size()<<" observed flower types; peak particles "<<peak<<"\n";
}

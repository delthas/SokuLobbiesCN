#include "RooftopFireworksAudio.hpp"
#include "RooftopFireworkRecordings.hpp"
#include <algorithm>
#include <array>
#include <cmath>
namespace RooftopFX {
namespace {
constexpr float Pi=3.14159265359f;
constexpr unsigned ReleaseFrames = SoundMixer::Rate / 250; // 4 ms splice
enum Cue {Rise,Shell,Grand,Far,Crackle,Pop,Sizzle,Air,CueCount};
std::uint32_t mixHash(std::uint64_t id) {
 std::uint32_t x=static_cast<std::uint32_t>(id)^static_cast<std::uint32_t>(id>>32)^0x9e3779b9u;
 x^=x>>16;x*=0x7feb352du;x^=x>>15;x*=0x846ca68bu;x^=x>>16;return x;
}
std::uint32_t eventRandom(const SoundEvent&e,unsigned salt=0) {
 return mixHash(e.id+salt+(static_cast<std::uint64_t>(e.variationSeed)<<32));
}
float eventUnit(const SoundEvent&e,unsigned salt) {return (eventRandom(e,salt)&65535u)/65535.f;}
}
struct SoundMixer::Impl {
 struct Sample {std::vector<std::array<float,2>> pcm;};
 struct Voice {
  SoundEvent source;
  unsigned sample=0; float position=0,step=1;
  float left=0,right=0,targetLeft=0,targetRight=0,gain=0,weight=0;
  float alpha=0.2f,targetAlpha=0.2f,lowL=0,lowR=0,width=1,targetWidth=1,echo=0;
  float filterScale=1,widthScale=1,echoScale=1;
  unsigned resumeFade=0;
  unsigned release=0;
  std::int64_t delay=0;
 };
 std::array<Sample,Recorded::ClipCount> bank;
 std::vector<Voice> voices, retiring;
 std::vector<std::array<float,2>> reflections;
 std::array<unsigned,CueCount> previous;
 std::array<unsigned,5> directHistory{{9999,9999,9999,9999,9999}};
 std::array<unsigned,CueCount> usedSamples{};
 unsigned lastDirect=9999,reflectionIndex=0;
 float wetL=0,wetR=0;
 float dcL=0,dcR=0,limiterGain=1;
 Impl():reflections(Rate*2) {
  voices.reserve(MaxVoices);retiring.reserve(4);previous.fill(9999);
  for(unsigned k=0;k<Recorded::ClipCount;++k) {
   const auto &clip=Recorded::clips[k];auto &p=bank[k].pcm;p.resize(clip.frames);
   for(unsigned i=0;i<clip.frames;++i)p[i]={clip.pcm[i*2]/32768.f,clip.pcm[i*2+1]/32768.f};
  }
 }
 unsigned choose(Cue type,const SoundEvent &e) {
  using namespace Recorded;
  static const std::vector<unsigned> pools[CueCount]={
   {RiseA,RiseB,RiseC},
   {Boom0,Boom1,Boom2,Boom3,Boom4,Boom5,Boom6,Boom7},
   {Boom0,Boom1,Boom3,Boom5,Far0,Boom7},
   {Far0,Boom1,Boom2,Boom3,Boom4,Boom5},
   {Crackle0,Crackle1,Crackle2,Crackle3},
   {Pop0,Pop1,Pop2,Pop3},
   {Tail0,Tail1,Tail2,Tail3},
   {AirA,AirB,AirC}};
  const auto &pool=pools[type];
  const bool direct=type==Shell||type==Grand||type==Far;
  std::array<unsigned,8> candidates{};unsigned count=0;
  for(unsigned pass=0;pass<2&&!count;++pass)for(auto sample:pool) {
   // Leave at least two choices in smaller pools; excluding five of six
   // clips would otherwise turn distant shots into a fixed six-shot loop.
   const auto recentEnd=directHistory.begin()+(std::min)(directHistory.size(),pool.size()-2);
   const bool recent=direct?std::find(directHistory.begin(),recentEnd,sample)!=recentEnd:sample==previous[type];
   if(!recent&&(pass||!(usedSamples[type]&(1u<<sample))))candidates[count++]=sample;
  }
  return count?candidates[eventRandom(e,static_cast<unsigned>(type)*157u)%count]:pool.front();
 }
 void remember(Cue type,unsigned sample) {
  previous[type]=sample;
  if(usedSamples[type]&(1u<<sample))usedSamples[type]=0;
  usedSamples[type]|=1u<<sample;
  if(type==Shell||type==Grand||type==Far){
   for(unsigned i=static_cast<unsigned>(directHistory.size())-1;i>0;--i)directHistory[i]=directHistory[i-1];
   directHistory[0]=sample;lastDirect=sample;
  }
 }
 void add(Cue type,const SoundEvent&e,const Acoustics&a,float volume,float extra,float weight,float elapsed) {
  const float variation=.84f+.30f*eventUnit(e,71u);
  weight*=variation;
  Voice v;v.source=e;v.sample=choose(type,e);
  v.step=.96f+.08f*eventUnit(e,31u);
  v.filterScale=.90f+.20f*eventUnit(e,103u);
  v.widthScale=.90f+.10f*eventUnit(e,137u);
  v.echoScale=.75f+.40f*eventUnit(e,199u);
  v.weight=weight*volume;v.gain=a.gain*v.weight;
  const float pan=a.pan*(1.f-.22f*a.width);
  v.left=v.targetLeft=std::sqrt((1.f-pan)*.5f)*v.gain;
  v.right=v.targetRight=std::sqrt((1.f+pan)*.5f)*v.gain;
  v.alpha=v.targetAlpha=1.f-std::exp(-2.f*Pi*a.cutoff*v.filterScale/Rate);
  v.width=v.targetWidth=a.width*v.widthScale;v.echo=a.echo*v.echoScale;
  // Compensate the complete cue time, including delayed crackle, rather than
  // clamping propagation first. If arrival has already passed, resume at the
  // corresponding recording position instead of replaying a late attack.
  const float remaining=a.delay+extra-std::max(0.f,elapsed);
  v.delay=static_cast<std::int64_t>(std::max(0.f,remaining)*Rate);
  if(remaining<0.f){
   // A short scheduling delay should not discard the main blast's transient.
   const bool direct=type==Shell||type==Grand||type==Far;
   if(!direct||remaining<-.060f)
    v.position=-remaining*Rate*v.step;
   v.resumeFade=Rate/500;
  }
  if(v.position+1>=bank[v.sample].pcm.size())return;
  if(voices.size()>=MaxVoices) {
   if(type==Sizzle||type==Air||type==Crackle)return;
   auto least=std::min_element(voices.begin(),voices.end(),[](const Voice&a,const Voice&b){return a.gain<b.gain;});
   if(least->gain>=v.gain)return;
   if(least->delay<=0 && least->position>0.f) {
    if(retiring.size()>=4)return;
    least->release=ReleaseFrames;
    retiring.push_back(*least);
   }
   voices.erase(least);
  }
  remember(type,v.sample);voices.push_back(v);
 }
};
SoundMixer::SoundMixer():_impl(new Impl){}
SoundMixer::~SoundMixer()=default;
unsigned SoundMixer::voices()const{return static_cast<unsigned>(_impl->voices.size());}
unsigned SoundMixer::lastDirectSample()const{return _impl->lastDirect;}
void SoundMixer::fadeOut() {
 auto &voices=_impl->voices;
 voices.erase(std::remove_if(voices.begin(),voices.end(),[](const Impl::Voice &v) {
  return v.delay>0 || v.position==0.f;
 }),voices.end());
 for(auto &v:voices)if(!v.release)v.release=ReleaseFrames;
}
void SoundMixer::clear() {
 _impl->voices.clear();_impl->retiring.clear();
 std::fill(_impl->reflections.begin(),_impl->reflections.end(),std::array<float,2>{0,0});
 _impl->wetL=_impl->wetR=0;
 _impl->dcL=_impl->dcR=0;_impl->limiterGain=1;
}
SoundMixer::Acoustics SoundMixer::spatial(const SoundEvent&e,Vec2 listener) {
 const float below=std::max(0.f,listener.y-1090.f),depth=std::clamp(e.depth,.5f,1.35f);
 const float z=150.f+(1.35f-depth)*650.f,dx=(e.pos.x-listener.x)*.42f,dy=(e.pos.y-listener.y)*.30f;
 const float distance=std::sqrt(z*z+dx*dx+dy*dy);
 const float range=std::clamp((distance-200.f)/530.f,0.f,1.f);
 const float walls=std::exp(-below/850.f)/(1.f+std::pow(below/240.f,2.f));
 Acoustics a{};
 a.distance=distance;a.delay=std::clamp(.04f+(distance-180.f)/1800.f,.04f,.30f);
 a.gain=walls/(1.f+std::pow(distance/320.f,1.6f));
 a.pan=std::clamp(dx/std::sqrt(dx*dx+z*z),-.88f,.88f);
 a.cutoff=std::clamp(12500.f*std::pow(.085f,range)/(1.f+below/160.f),240.f,12500.f);
 a.width=(.08f+.92f*std::pow(1.f-range,1.4f))/(1.f+below/450.f);
 a.echo=.08f+.14f*range;
 return a;
}
void SoundMixer::submit(const SoundEvent&e,Vec2 listener,float volume,float elapsed) {
 auto a=spatial(e,listener);volume=std::clamp(volume,0.f,1.f);
 if(a.gain*volume<.001f)return;
 const unsigned choice=eventRandom(e);
 if(e.kind==SoundKind::Launch||e.kind==SoundKind::Ascent) {
  a.delay=std::clamp(a.delay*.35f,.025f,.10f);
  // Recorded lift thumps/air, without a repeated synthetic whistle overlay.
  _impl->add(e.kind==SoundKind::Ascent||e.strength<.4f?Air:Rise,e,a,volume,0.f,.32f*e.strength,elapsed);return;
 }
 if(e.kind==SoundKind::Child){_impl->add(Pop,e,a,volume,0.f,.16f,elapsed);return;}
 const bool grand=e.style==BurstStyle::Yonshakudama;
 const bool far=e.depth<.78f||a.distance>650.f;
 _impl->add(far?Far:grand?Grand:Shell,e,a,volume,0.f,.78f*std::min(1.4f,e.strength),elapsed);
 const bool crackle=e.variant==BurstVariant::Twinkle||e.variant==BurstVariant::Reignite||e.style==BurstStyle::Strobe||e.style==BurstStyle::AfterglowStrobe||e.style==BurstStyle::ThousandBloom||e.style==BurstStyle::Crossette||e.style==BurstStyle::LayeredBloom;
 const bool tail=e.variant==BurstVariant::ColorShift||e.style==BurstStyle::Willow||e.style==BurstStyle::Waterfall||e.style==BurstStyle::ColorChange||e.style==BurstStyle::ColorWheel||e.style==BurstStyle::PetalBloom||grand;
 if(crackle&&choice%4!=0&&_impl->voices.size()<22)
  _impl->add(Crackle,e,a,volume,e.variant==BurstVariant::Reignite&&e.effectDuration>0.f?e.effectDuration*.55f:e.style==BurstStyle::AfterglowStrobe||e.variant==BurstVariant::Reignite?2.25f:e.style==BurstStyle::LayeredBloom?1.35f:.16f+(choice%8)*.025f,.24f,elapsed);
 else if(tail&&choice%3!=0)_impl->add(Sizzle,e,a,volume,.24f,.14f,elapsed);
}
void SoundMixer::setListener(Vec2 listener) {
 for(auto &v:_impl->voices) {
  const auto a=spatial(v.source,listener);const float pan=a.pan*(1.f-.22f*a.width);
  v.gain=a.gain*v.weight;v.echo=a.echo*v.echoScale;
  v.targetLeft=std::sqrt((1.f-pan)*.5f)*a.gain*v.weight;
  v.targetRight=std::sqrt((1.f+pan)*.5f)*a.gain*v.weight;
  v.targetAlpha=1.f-std::exp(-2.f*Pi*a.cutoff*v.filterScale/Rate);v.targetWidth=a.width*v.widthScale;
 }
}
void SoundMixer::render(std::int16_t*out,unsigned frames) {
 auto &m=*_impl;
 for(unsigned frame=0;frame<frames;++frame) {
  float left=0,right=0,sendL=0,sendR=0;
  const auto mixVoice=[&](Impl::Voice &v, bool retiring) {
   if(retiring && !v.release)return;
   v.left+=.0015f*(v.targetLeft-v.left);v.right+=.0015f*(v.targetRight-v.right);
   v.width+=.0015f*(v.targetWidth-v.width);
   v.alpha+=.0015f*(v.targetAlpha-v.alpha);
   if(v.delay>0){--v.delay;return;}
   const auto &s=m.bank[v.sample].pcm;const unsigned at=static_cast<unsigned>(v.position);
   if(at+1>=s.size()){if(retiring)v.release=0;return;}
   const float f=v.position-at;
   const float sl=s[at][0]+(s[at+1][0]-s[at][0])*f,sr=s[at][1]+(s[at+1][1]-s[at][1])*f;
   const float fade=v.resumeFade?1.f-static_cast<float>(v.resumeFade--)/(Rate/500):1.f;
   const float mid=(sl+sr)*.5f*fade,side=(sl-sr)*.5f*v.width*fade;
   v.lowL+=v.alpha*(mid+side-v.lowL);v.lowR+=v.alpha*(mid-side-v.lowR);
   const float release=retiring?static_cast<float>(--v.release)/ReleaseFrames:1.f;
   left+=v.lowL*v.left*release;right+=v.lowR*v.right*release;
   sendL+=v.lowL*v.left*v.echo*release;sendR+=v.lowR*v.right*v.echo*release;
   v.position+=v.step;
   if(retiring && !v.release)v.position=static_cast<float>(s.size());
  };
  for(auto &v:m.voices)mixVoice(v,v.release!=0);
  for(auto &v:m.retiring)mixVoice(v,true);
  const auto tap=[&](float seconds,unsigned channel) {
   const unsigned i=(m.reflectionIndex+m.reflections.size()-static_cast<unsigned>(seconds*Rate))%m.reflections.size();
   return m.reflections[i][channel];
  };
  // Quiet, diffuse reflections. The original recording supplies the main tail.
  const float el=tap(.137f,1)*.12f+tap(.223f,0)*.10f+tap(.347f,1)*.08f+tap(.491f,0)*.06f+tap(.683f,1)*.04f;
  const float er=tap(.163f,0)*.12f+tap(.271f,1)*.10f+tap(.389f,0)*.08f+tap(.547f,1)*.06f+tap(.739f,0)*.04f;
  m.wetL+=.10f*(el-m.wetL);m.wetR+=.10f*(er-m.wetR);
  m.reflections[m.reflectionIndex]={sendL+m.wetL*.03f,sendR+m.wetR*.03f};
  m.reflectionIndex=(m.reflectionIndex+1)%m.reflections.size();
  left=(left+m.wetL)*1.65f;right=(right+m.wetR)*1.65f;
  // Remove low-frequency bias and use one limiter for both stereo channels.
  m.dcL+=.0023f*(left-m.dcL);m.dcR+=.0023f*(right-m.dcR);
  left-=m.dcL;right-=m.dcR;
  const float peak=std::max(std::abs(left),std::abs(right));
  const float allowed=peak>.88f?.88f/peak:1.f;
  m.limiterGain=std::min(allowed,m.limiterGain+.00038f*(1.f-m.limiterGain));
  out[frame*2]=static_cast<std::int16_t>(left*m.limiterGain*32767.f);
  out[frame*2+1]=static_cast<std::int16_t>(right*m.limiterGain*32767.f);
 }
 m.voices.erase(std::remove_if(m.voices.begin(),m.voices.end(),[&](const Impl::Voice&v) {
  return v.delay<=0&&v.position+1>=m.bank[v.sample].pcm.size();
 }),m.voices.end());
 m.retiring.erase(std::remove_if(m.retiring.begin(),m.retiring.end(),[](const Impl::Voice&v) {
  return v.release==0;
 }),m.retiring.end());
}
std::vector<SoundEvent> SoundCollector::collect(const Simulation &s,bool active) {
	std::vector<SoundEvent> result;
	if(!active){_ready=false;return result;}
	if(!_ready||_seed!=s.soundSeed()||s.soundTime()<_time||
		s.soundTime()-_time>0.5) {
		_ready=true;_seed=s.soundSeed();_last=s.lastSoundId();_time=s.soundTime();
		// A listener arriving during a flight hears only the ongoing whistle,
		// never a replay of the earlier launch thump or historical explosions.
		unsigned index=0;
		for(const auto &p:s.particles()) if(p.rocket&&p.lifetime-p.age>0.3f) {
			result.push_back({0x80000000ULL+index++,_time,p.pos,BurstStyle::Peony,
				SoundKind::Ascent,1.f,0.45f,s.soundSeed()});
		}
		return result;
	}
	for(unsigned i=0;i<s.soundEventCount();++i) {
		const auto &e=s.soundEvent(i);
		if(e.id>_last&&s.soundTime()-e.time<0.25)result.push_back(e);
	}
	_last=s.lastSoundId();_time=s.soundTime();
	return result;
}
}

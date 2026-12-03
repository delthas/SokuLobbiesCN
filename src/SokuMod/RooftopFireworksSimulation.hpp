#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <ctime>
#include <vector>

// World-space, render-independent fireworks. RGB and light intensity use [0, 1].
// previous is the position at the beginning of the last public step(), so a
// renderer can draw motion streaks without advancing or otherwise changing state.
namespace RooftopFX {

enum class BurstStyle {
	Random = -1, Willow, Peony, Pistil, Chrysanthemum,
	Strobe, ThousandBloom, Crossette, Palm, Ring, Yonshakudama,
	Dahlia, Fish, FallingLeaves, Waterfall, Heart, LoveMessage, YearMessage, ColorChange, AfterglowStrobe, ColorWheel,
	LayeredBloom, PetalBloom
};
enum class BurstVariant { Plain, Twinkle, Reignite, ColorShift };
struct Vec2 { float x = 0.f, y = 0.f; };
struct RGB { float r = 1.f, g = 1.f, b = 1.f; };
enum class SoundKind { Launch, Burst, Child, Ascent };
struct SoundEvent {
	std::uint64_t id=0;
	double time=0;
	Vec2 pos;
	BurstStyle style=BurstStyle::Peony;
	SoundKind kind=SoundKind::Burst;
	float depth=1.f, strength=1.f;
	std::uint32_t variationSeed=0;
	BurstVariant variant=BurstVariant::Plain;
	float effectDuration=0.f;
};
struct Particle {
	Vec2 pos, previous, velocity;
	RGB color;
	float age = 0.f, lifetime = 1.f, size = 1.f;
	bool rocket = false;
	float shimmer = 1.f, trailScale = 1.f, depthBrightness = 1.f;
	std::array<Vec2, 24> history{};
	std::uint8_t historyCount = 0;
	std::array<RGB,24> historyColors{};
	float headGlow=1.15f;
	float trailVisibility=1.f;
	std::array<float,24> historyVisibility{};
	bool burning=false;
	float coolingHold=0.f;
	float coloredHalo=0.f;
};
// Geometry cools independently of head twinkle. Keep readable glyphs full-size
// through their hold/release, then smoothly contract to zero at natural expiry.
inline float coolingScale(float age,float lifetime,float hold=0.f)
{
	const float duration=(std::max)(lifetime,.001f);
	const float start=(std::max)(duration*.45f,(std::min)(duration*.88f,hold));
	const float t=std::clamp((age-start)/(duration-start),0.f,1.f);
	return 1.f-t*t*(3.f-2.f*t);
}
inline float particleCoolingScale(const Particle &particle)
{
	return particle.rocket||particle.burning?1.f:
		coolingScale(particle.age,particle.lifetime,particle.coolingHold);
}
struct Light {
	Vec2 pos;
	RGB color;
	float intensity = 0.f, radius = 0.f;
	float backlight = 1.f;
	bool rocket = false;
	std::uint64_t sourceId = 0; // Stable diagnostic identity; rockets are immediate, ID 0.
	float visualScale=1.f; // Local sky bloom only; does not change lighting reach.
	float ignition=0.f; // Brief local burst flash, separate from lingering bloom.
};

class Simulation {
public:
	static constexpr std::size_t kMaxParticles = 1800;
	static constexpr std::size_t kMaxLights = 4;
	static constexpr std::size_t kMaxRetiredSkyGlows = 64;
	static constexpr std::size_t kMaxSkyGlows = kMaxLights + kMaxRetiredSkyGlows;
	static constexpr unsigned kMaxRockets = 4;
	static constexpr unsigned kStyleCount = 22;
	static constexpr unsigned kRegularStyleCount = kStyleCount - 3;
	static constexpr std::uint32_t kDefaultSeed = 0x534F4B55u;
	static constexpr float kPlaybackSpeed = 0.62f;

	explicit Simulation(std::uint32_t seed = kDefaultSeed) { reset(seed); }

	void reset(std::uint32_t seed = kDefaultSeed, BurstStyle style = BurstStyle::Random,BurstVariant variant=BurstVariant::Plain)
	{
		_rng = seed ? seed : 0x6D2B79F5u;
		_soundSeed=_rng; _soundSequence=0; _soundCount=0; _soundHead=0;
		_soundTime=0; _lastChildSound=-10;
		setCalendarTime(static_cast<std::int64_t>(std::time(nullptr))*1000);
		_particles.clear();
		_dynamics.clear();
		_flashes.clear();
		_retiredSkyFlashes.clear();
		_skyGlows.clear();
		_lights.clear();
		_lightSlots = {};
		_nextFlashId = 0;
		_particles.reserve(kMaxParticles);
		_dynamics.reserve(kMaxParticles);
		_flashes.reserve(kMaxLights);
		_retiredSkyFlashes.reserve(kMaxRetiredSkyGlows);
		_skyGlows.reserve(kMaxSkyGlows);
		_lights.reserve(kMaxLights);
		_forcedStyle = static_cast<int>(style) >= 0 && static_cast<unsigned>(style) < kStyleCount ? style : BurstStyle::Random;
		_forcedVariant=variant;
		_lastStyle = BurstStyle::Random;
		_lastLaunched = BurstStyle::Random;
		_sinceGrand = 0;
		_nextGrand = 20 + _next() % 9;
		_bagCursor = kRegularStyleCount;
		_burstCount = _secondaryCount = 0;
		_group = 0;
		_emissionEnabled = true;
		_grandEmissionEnabled = _wordEmissionEnabled = true;
		_yearEmissionEnabled=true;
		_nextWordStyle=BurstStyle::LoveMessage;
		_newYearSegment=false;
		_themeWait = _range(20.f, 30.f) * kPlaybackSpeed;
		_themeRemaining = 0.f;
		_themeLaunchesLeft = 0;
		_themeTarget = 0;
		_waveActive = false;
		_waveGrandUsed = false;
		_wavePrelude = false;
		_waveEmissionEnabled = true;
		_waveShot = 0;
		_waveTarget = 49;
		_waveMainTarget=49;_encoreWaves=0;
		_waveLastFamily=_wavePreviousFamily=-1;
		_waveMidStyle=BurstStyle::Peony;
		_wavePlanIndex=20;
		_wavePaletteCursor=6;
		_waveHueIndex=-10;
		_lastShowHue=-1;_waveHueDirection=1;_waveUsedHues=0;
		_paletteWavesLeft=0;
		_waveClock = 0.f;
		_waveWait = _range(240.f,300.f)*kPlaybackSpeed;
		_themeEmissionEnabled = true;
		_themeStyle = BurstStyle::Random;
		_wordWait = _isMessage(_forcedStyle) ? 0.f : _range(45.f, 65.f) * kPlaybackSpeed;
		_wordIndex = -1;
		_wordShowsStarted=0;
		_wordReserved=0;
		_companionsLeft = 0;
		_doubleLaunch = -1.f;
		_nextLaunch = _range(0.90f, 1.35f);
		if (!_isMessage(_forcedStyle)) _launch(true);
		// Start with one rocket already climbing into the rooftop viewport.
		_emissionEnabled = false;
		_nextLaunch += 0.6f;
		for (unsigned i = 0; i < 72; ++i)
			_advance(1.f / 120.f);
		_emissionEnabled = true;
		for (auto &p : _particles)
			p.previous = p.pos;
		_refreshLights();
	}

	void step(float dt)
	{
		if (!std::isfinite(dt) || dt <= 0.f)
			return;
		// A debugger pause or window stall must not create an enormous burst.
		dt = (std::min)(dt, 0.1f);
		// Slow the entire visual sequence together without changing the
		// trajectory, flower shape, or the game's update/network cadence.
		dt *= kPlaybackSpeed;
		for (auto &p : _particles)
			p.previous = p.pos;
		const unsigned steps = static_cast<unsigned>(std::ceil(dt * 120.f));
		const float h = dt / static_cast<float>(steps);
		for (unsigned i = 0; i < steps; ++i)
			_advance(h);
		_refreshLights();
	}

	const std::vector<Particle> &particles() const { return _particles; }
	double soundTime() const { return _soundTime; }
	std::uint32_t soundSeed() const { return _soundSeed; }
	std::uint64_t lastSoundId() const { return _soundSequence; }
	unsigned soundEventCount() const { return _soundCount; }
	const SoundEvent &soundEvent(unsigned i) const { return _soundEvents[(_soundHead+96-_soundCount+i)%96]; }
	const std::vector<Light> &lights() const { return _lights; }
	// Local bloom follows the flower's full lifetime, independent of the
	// four environment-light slots used for walls and avatars.
	const std::vector<Light> &skyGlows() const { return _skyGlows; }
	void setEmissionEnabled(bool enabled)
	{
		_emissionEnabled = enabled;
		if (!enabled)
			_doubleLaunch = -1.f;
	}
	void setGrandEmissionEnabled(bool enabled) { _grandEmissionEnabled = enabled; }
	void setWordEmissionEnabled(bool enabled) { _wordEmissionEnabled = enabled; }
	void setYearEmissionEnabled(bool enabled) { _yearEmissionEnabled = enabled; }
	void setCalendarTime(std::int64_t unixMilliseconds)
	{
		// A single calendar zone for all clients preserves the shared show at
		// New Year, regardless of each player's Windows timezone.
		const std::time_t seconds = static_cast<std::time_t>(unixMilliseconds/1000 + 8*3600);
		std::tm date{};
		if (gmtime_s(&date, &seconds)==0)
			_calendarYear = static_cast<unsigned>(date.tm_year+1900);
	}
	unsigned calendarYear() const { return _calendarYear; }
	bool newYearSegment() const { return _newYearSegment; }
	void resetForSharedSegment(std::uint32_t seed,std::int64_t unixMilliseconds)
	{
		const std::time_t seconds=static_cast<std::time_t>(unixMilliseconds/1000+8*3600);
		std::tm date{};
		const bool midnight=gmtime_s(&date,&seconds)==0&&date.tm_mon==0&&date.tm_mday==1&&
			date.tm_hour==0&&date.tm_min==0&&date.tm_sec==0;
		// Midnight is part of the deterministic segment, not a client-side
		// year-change callback: late joins/seeks see the same volley once.
		reset(seed,midnight?BurstStyle::YearMessage:BurstStyle::Random);
		setCalendarTime(unixMilliseconds);
		if(!midnight)return;
		_newYearSegment=true;
		_forcedStyle=BurstStyle::Random;
		_wordStyle=BurstStyle::YearMessage;
		_wordLength=4;
		_wordShowsStarted=1;
		_wordReserved=_wordLength+8+2*180+6*48;
		for(unsigned glyph=0;glyph<_wordLength;++glyph)_wordReserved+=_glyphParticleCount(glyph,true);
		_wordIndex=0;
		if(_launchWordShells())_wordIndex=static_cast<int>(_wordLength);
		_refreshLights();
	}
	void setThemeEmissionEnabled(bool enabled) { _themeEmissionEnabled = enabled; }
	void setWaveEmissionEnabled(bool enabled) { _waveEmissionEnabled = enabled; }
	unsigned themeLaunchesLeft() const { return _themeLaunchesLeft; }
	unsigned themeTarget() const { return _themeTarget; }
	BurstStyle activeTheme() const { return _themeRemaining > 0.f ? _themeStyle : BurstStyle::Random; }
	bool wordShowActive() const { return _wordIndex >= 0; }
	BurstStyle activeWordStyle() const { return wordShowActive()?_wordStyle:BurstStyle::Random; }
	unsigned wordShowsStarted() const { return _wordShowsStarted; }
	bool waveShowActive() const { return _waveActive; }
	unsigned waveShots() const { return _waveShot; }
	unsigned waveTarget() const { return _waveTarget; }
	unsigned waveMainTarget() const { return _waveMainTarget; }
	bool highFrequencyShowActive() const { return _waveActive&&_waveShot>=_waveMainTarget&&_waveTarget>_waveMainTarget; }
	unsigned waveColorCount() const { return _waveColors; }
	RGB wavePrimary() const { return _wavePrimary; }
	RGB waveAccent() const { return _waveAccent; }
	BurstStyle lastBurstStyle() const { return _lastStyle; }
	std::uint32_t burstCount() const { return _burstCount; }
	std::uint32_t secondaryBurstCount() const { return _secondaryCount; }
	std::size_t pendingChildren() const
	{
		std::size_t count = 0;
		for (const auto &d : _dynamics)
			count += d.child != ChildKind::None;
		return count;
	}
	static const char *styleName(BurstStyle style)
	{
		switch (style) {
		case BurstStyle::Willow: return "Willow";
		case BurstStyle::Peony: return "Peony";
		case BurstStyle::Pistil: return "Pistil";
		case BurstStyle::Chrysanthemum: return "Chrysanthemum";
		case BurstStyle::Strobe: return "Strobe";
		case BurstStyle::ThousandBloom: return "Thousand Bloom";
		case BurstStyle::Crossette: return "Crossette";
		case BurstStyle::Palm: return "Palm";
		case BurstStyle::Ring: return "Ring";
		case BurstStyle::Yonshakudama: return "Yonshakudama";
		case BurstStyle::Dahlia: return "Dahlia";
		case BurstStyle::Fish: return "Fish";
		case BurstStyle::FallingLeaves: return "Falling Leaves";
		case BurstStyle::Waterfall: return "Waterfall";
		case BurstStyle::Heart: return "Heart";
		case BurstStyle::LoveMessage: return "I Heart SOKU";
		case BurstStyle::YearMessage: return "Current Year";
		case BurstStyle::ColorChange: return "Color Changing Shell";
		case BurstStyle::AfterglowStrobe: return "Afterglow Strobe";
		case BurstStyle::ColorWheel: return "Rotating Color Ring";
		case BurstStyle::LayeredBloom: return "Two-Stage Branching Rings";
		case BurstStyle::PetalBloom: return "Curled Golden Petals";
		default: return "Random";
		}
	}

private:
	static bool _isMessage(BurstStyle style) { return style == BurstStyle::LoveMessage || style == BurstStyle::YearMessage; }
	static constexpr float kPi = 3.14159265358979323846f;
	enum class ChildKind { None, Flower, Cross, Word, WordCompanion };
	struct Dynamics {
		float drag = 1.15f, gravity = 37.f;
		float blinkPhase = 0.f, blinkRate = 0.f, depthScale = 1.f;
		float historyClock = 0.f;
		float motionPhase = 0.f, motionRate = 0.f, motionStrength = 0.f;
		float twinkleFloor = 0.28f;
		bool curvedTrail = false;
		bool ascentFlame = false;
		bool wordCompanion = false;
		unsigned reservedStars=48;
		unsigned trailSamples=24;
		int glyph = -1;
		unsigned showLayer = 0;
		unsigned showColors = 2;
		RGB showThird;
		RGB glyphColor;
		bool colorShift=false;
		bool colorWheel=false;
		float wheelHue=0.f;
		RGB stageA,stageB,stageC;
		float colorOffset=0.f;
		float revealAt=0.f;
		Vec2 petalOrigin;
		float petalTilt=0.f;
		float petalLift=1.f,petalGravity=1.05f;
		float trailEmission=1.f;
		BurstVariant variant=BurstVariant::Plain;
		float colorTimeScale=1.f;
		float childRadius = 0.f;
		RGB childColor, childAccent;
		std::uint32_t group = 0;
		unsigned childCount = 0;
		ChildKind child = ChildKind::None;
		BurstStyle style = BurstStyle::Random;
	};
	struct Flash {
		Vec2 pos;
		RGB color;
		float age, amplitude, radius, lifetime;
		std::uint32_t group;
		bool secondary;
		unsigned samples;
		std::uint64_t id;
		bool colorShift=false,lateBlink=false;
		bool colorWheel=false;
		float wheelHue=0.f;
		bool doubleBloom=false;
		RGB stageA,stageB,stageC;
		bool word=false;
		float colorTimeScale=1.f;
		bool scaledReignite=false;
	};
	struct LightSlot {
		Light output;
		std::uint64_t id = 0;
		float retirementAge = 0.f, retirementPower = 0.f;
		float attackAge = 0.f;
		bool retiring = false, recycled = false;
	};
	struct Burst { Vec2 pos; Dynamics dynamics; float brightness; };
	struct PendingChild { Vec2 pos, velocity; Dynamics dynamics; float brightness; };
	struct Trail { Vec2 pos; float depth, brightness; };
	struct Palette {
		RGB color[3];
		unsigned count;
	};

	std::uint32_t _rng = kDefaultSeed;
	std::uint32_t _group = 0, _burstCount = 0, _secondaryCount = 0;
	float _nextLaunch = 0.f, _doubleLaunch = -1.f;
	bool _emissionEnabled = true;
	bool _grandEmissionEnabled = true, _wordEmissionEnabled = true;
	bool _yearEmissionEnabled=true;
	BurstStyle _nextWordStyle=BurstStyle::LoveMessage;
	float _themeWait = 0.f, _themeRemaining = 0.f, _wordWait = 0.f;
	unsigned _themeLaunchesLeft = 0;
	unsigned _themeTarget = 0;
	bool _themeEmissionEnabled = true;
	int _wordIndex = -1;
	unsigned _wordShowsStarted=0;
	unsigned _wordReserved=0;
	int _lastShowHue=-1,_waveHueDirection=1;
	unsigned _waveUsedHues=0;
	unsigned _paletteWavesLeft=0;
	unsigned _wordLength = 6, _companionsLeft = 0;
	unsigned _calendarYear = 2026;
	bool _newYearSegment=false;
	bool _waveActive = false;
	bool _waveGrandUsed = false;
	bool _wavePrelude = false;
	bool _waveEmissionEnabled = true;
	unsigned _waveShot = 0;
	unsigned _waveTarget = 49, _wavePattern = 0;
	unsigned _waveMainTarget=49,_encoreWaves=0;
	int _waveLastFamily=-1,_wavePreviousFamily=-1;
	std::array<BurstStyle,20> _wavePlan{};
	unsigned _wavePlanIndex=0;
	float _waveWait = 0.f, _waveClock = 0.f;
	BurstStyle _waveStyle = BurstStyle::Peony;
	BurstStyle _waveMidStyle = BurstStyle::Peony;
	RGB _wavePrimary, _waveAccent;
	RGB _waveThird;
	unsigned _waveColors=2, _wavePaletteCursor=6;
	unsigned _wavePaletteBag[6]{};
	int _waveHueIndex=-10;
	float _companionClock = 0.f;
	BurstStyle _wordStyle = BurstStyle::LoveMessage;
	BurstStyle _themeStyle = BurstStyle::Random;
	BurstStyle _forcedStyle = BurstStyle::Random, _lastStyle = BurstStyle::Random;
	BurstVariant _forcedVariant=BurstVariant::Plain;
	BurstStyle _lastLaunched = BurstStyle::Random;
	unsigned _sinceGrand = 0, _nextGrand = 10;
	BurstStyle _bag[kRegularStyleCount]{};
	unsigned _bagCursor = kRegularStyleCount;
	std::vector<Particle> _particles;
	std::vector<Dynamics> _dynamics;
	std::vector<Flash> _flashes;
	std::vector<Flash> _retiredSkyFlashes;
	std::vector<Light> _skyGlows;
	std::vector<Light> _lights;
	std::array<LightSlot, kMaxLights> _lightSlots{};
	std::uint64_t _nextFlashId = 0;
	std::array<SoundEvent,96> _soundEvents{};
	unsigned _soundHead=0, _soundCount=0;
	std::uint64_t _soundSequence=0;
	std::uint32_t _soundSeed=0;
	double _soundTime=0, _lastChildSound=-10;
	void _sound(SoundKind kind, Vec2 pos, BurstStyle style, float depth, float strength,BurstVariant variant=BurstVariant::Plain,float effectDuration=0.f)
	{
		_soundEvents[_soundHead]={++_soundSequence,_soundTime,pos,style,kind,depth,strength,_soundSeed,variant,effectDuration};
		_soundHead=(_soundHead+1)%96;
		_soundCount=(std::min)(96u,_soundCount+1);
	}

	std::uint32_t _next()
	{
		// Private xorshift32: never changes the game's rand() sequence.
		_rng ^= _rng << 13;
		_rng ^= _rng >> 17;
		_rng ^= _rng << 5;
		return _rng;
	}

	float _unit() { return static_cast<float>(_next() >> 8) * (1.f / 16777216.f); }
	float _range(float low, float high) { return low + (high - low) * _unit(); }

	static RGB _hsv(float h, float s, float v)
	{
		h -= std::floor(h);
		const float sector = h * 6.f;
		const unsigned i = static_cast<unsigned>(sector);
		const float f = sector - static_cast<float>(i);
		const float p = v * (1.f - s), q = v * (1.f - s * f);
		const float t = v * (1.f - s * (1.f - f));
		switch (i % 6) {
		case 0: return {v, t, p};
		case 1: return {q, v, p};
		case 2: return {p, v, t};
		case 3: return {p, q, v};
		case 4: return {t, p, v};
		default: return {v, p, q};
		}
	}

	Palette _palette(unsigned style)
	{
		if (style == 0)
			return {{{1.f, 0.65f, 0.19f}, {1.f, 0.87f, 0.47f}, {1.f, 0.43f, 0.14f}}, 2};
		const float hue = _unit();
		const unsigned scheme = _next() % 4;
		Palette result{};
		result.count = scheme == 3 ? 3u : (scheme == 0 ? 1u : 2u);
		result.color[0] = _hsv(hue, _range(0.65f, 0.9f), 1.f);
		result.color[1] = _hsv(hue + (style==static_cast<unsigned>(BurstStyle::LayeredBloom)?.12f:scheme == 3 ? -.055f : .065f), 0.76f, 1.f);
		result.color[2] = _hsv(hue + .055f, 0.76f, 1.f);
		if (scheme == 2)
			result.color[1] = _hsv(hue, .16f, 1.f);
		return result;
	}

	BurstStyle _chooseStyle()
	{
		if (_forcedStyle != BurstStyle::Random &&
			(_forcedStyle != BurstStyle::Yonshakudama || _grandEmissionEnabled))
			return _forcedStyle;
		if (_themeRemaining > 0.f && (_themeStyle != BurstStyle::Yonshakudama || _grandEmissionEnabled))
			return _themeStyle;
		if (_grandEmissionEnabled && _sinceGrand >= _nextGrand) {
			_sinceGrand = 0;
			_nextGrand = 20 + _next() % 9;
			return BurstStyle::Yonshakudama;
		}
		++_sinceGrand;
		if (_bagCursor == kRegularStyleCount) {
			for (unsigned i = 0; i < kRegularStyleCount; ++i)
				_bag[i] = static_cast<BurstStyle>(i < 9 ? i : i < 14 ? i + 1 : i + 3);
			for (unsigned i = kRegularStyleCount - 1; i > 0; --i)
				std::swap(_bag[i], _bag[_next() % (i + 1)]);
			if (_bag[0] == _lastStyle)
				std::swap(_bag[0], _bag[1]);
			_bagCursor = 0;
		}
		return _bag[_bagCursor++];
	}

	unsigned _flowerSpace() const
	{
		const auto limit=kMaxParticles-(std::min)(kMaxParticles,static_cast<std::size_t>(_wordReserved));
		return _particles.size()>=limit?0u:static_cast<unsigned>(limit-_particles.size());
	}

	void _addParticle(Vec2 pos, Vec2 velocity, RGB color, float lifetime, float size,
		const Dynamics &dynamics, float brightness, float trail = 1.f, bool rocket = false,float headGlow=1.15f)
	{
		const bool wordParticle=(_isMessage(dynamics.style)&&dynamics.glyph!=-1)||dynamics.wordCompanion;
		if (_particles.size() >= kMaxParticles || (!wordParticle&&!_flowerSpace()))
			return;
		if(wordParticle&&_wordReserved)--_wordReserved;
		_particles.push_back({pos, pos, velocity, color, 0.f, lifetime, size, rocket, 1.f, trail, brightness});
		_particles.back().headGlow=headGlow;
		_particles.back().burning=rocket||dynamics.ascentFlame;
		_particles.back().coolingHold=dynamics.glyph>=0&&!rocket?dynamics.motionPhase+.6f:0.f;
		_particles.back().coloredHalo=dynamics.colorWheel?1.f:0.f;
		_particles.back().trailVisibility=dynamics.revealAt>0.f?0.f:dynamics.trailEmission;
		if(dynamics.revealAt>0.f)_particles.back().shimmer=0.f;
		if (dynamics.curvedTrail) {
			_particles.back().history[0] = pos;
			_particles.back().historyColors[0] = color;
			_particles.back().historyVisibility[0] = _particles.back().trailVisibility;
			_particles.back().historyCount = 1;
		}
		_dynamics.push_back(dynamics);
	}

	bool _launch(bool first = false, bool companion = false, bool residualCompanion = false)
	{
		const bool staged = _waveActive && !residualCompanion;
		// Keep the last themed shells isolated until they have burst.
		if (_themeRemaining > 0.f && !_themeLaunchesLeft)
			return false;
		// Leave room for existing flowers and delayed child bursts instead of
		// increasing the GPU particle budget to obtain a busier launch rhythm.
		if (_flowerSpace() <= 400)
			return false;
		unsigned active = 0;
		for (const auto &p : _particles)
			active += p.rocket;
		// Once the first digit has launched, reserve room for the rest of the
		// word so dense companions cannot stretch the lettering sequence.
		if (companion && !staged && _wordIndex>0 &&
			_wordIndex<static_cast<int>(_wordLength) && active>=1)
			return false;
		if (active >= kMaxRockets)
			return false;
		// The first shell is beside the right tower, visible from the roof lift.
		const unsigned waveLocal = _waveShot%7;
		static const unsigned upperOrder[6][4]={{0,1,2,3},{0,3,1,2},{1,2,0,3},{3,2,1,0},{0,1,2,3},{3,2,1,0}};
		static const unsigned middleOrder[6][3]={{0,1,2},{0,2,1},{1,0,2},{2,1,0},{0,1,2},{2,1,0}};
		const unsigned lane = waveLocal<4 ? upperOrder[_wavePattern][waveLocal] : middleOrder[_wavePattern][waveLocal-4];
		const float x = staged ? (waveLocal<4 ? 1830.f+220.f*lane : 1940.f+220.f*lane) : companion ? _range(1830.f, 2490.f) : first ? _range(1880.f, 1930.f) :
			(_unit() < 0.4f ? _range(610.f, 890.f) : _range(1850.f, 2460.f));
		const float depthChoice = _unit();
		Dynamics dynamics;
		dynamics.depthScale = depthChoice < 0.3f ? _range(0.6f, 0.75f) :
			(depthChoice < 0.7f ? _range(0.85f, 1.f) : _range(1.15f, 1.3f));
		dynamics.drag = 0.08f;
		dynamics.gravity = 92.f;
		if (staged) {
			dynamics.style = waveLocal<4 ? _waveStyle : _waveMidStyle;
			dynamics.depthScale = 1.f;
			dynamics.showLayer = waveLocal<4 ? 1 : 2;
			dynamics.childColor = _wavePrimary;
			dynamics.childAccent = _waveAccent;
			dynamics.showThird = _waveThird;
			dynamics.showColors = _waveColors;
		} else if (companion) {
			do {
				const unsigned pick = _next()%kRegularStyleCount;
				dynamics.style = static_cast<BurstStyle>(pick<9?pick:pick<14?pick+1:pick+3);
			} while(dynamics.style==BurstStyle::ColorWheel);
			dynamics.depthScale = 0.8f;
		} else dynamics.style = _chooseStyle();
		dynamics.group = ++_group;
		float brightness = depthChoice < 0.3f ? _range(0.55f, 0.7f) :
			(depthChoice < 0.7f ? _range(0.82f, 1.f) : _range(1.f, 1.15f));
		const bool grand = dynamics.style == BurstStyle::Yonshakudama;
		const float flight = staged ? (waveLocal<4 ? 1.45f : 0.95f) : grand ? _range(1.8f, 2.2f) : _range(1.25f, 1.6f);
		// Mix skyline levels instead of aligning every flower with the hills.
		// About forty percent stay in the normal roof camera; distant flowers
		// tend higher. The initial ordinary shell remains easy to spot.
		const float targetY = staged ? (waveLocal<4 ? (_wavePattern>=4 ? 640.f : 650.f-(_wavePattern==2 ? (lane==1||lane==2?60.f:0.f) : 10.f*((_waveShot/7)%3))) : 805.f+(_wavePattern==1&&lane==1?40.f:0.f)) : companion ? _range(540.f, 780.f) : grand ? _range(400.f, 560.f) :
			(first ? _range(710.f, 780.f) :
			(_unit() < 0.4f ? _range(705.f, 800.f) :
			(depthChoice < 0.3f ? _range(540.f, 635.f) :
			(depthChoice < 0.7f ? _range(585.f, 690.f) : _range(620.f, 710.f)))));
		if (grand) {
			dynamics.depthScale = 1.22f;
			brightness = 1.1f;
			_nextLaunch = _range(1.6f, 2.1f);
			_doubleLaunch = -1.f;
		}
		_lastLaunched = dynamics.style;
		constexpr float drag = 0.08f, gravity = 92.f;
		const float integral = (1.f - std::exp(-drag * flight)) / drag;
		const float initialY = (targetY - 1110.f - gravity / drag * (flight - integral)) / integral;
		_addParticle({x, 1110.f}, {_range(-12.f, 12.f), initialY},
			{1.f, 0.76f, 0.36f}, flight, (grand ? 2.4f : 1.8f) * dynamics.depthScale,
			dynamics, brightness, grand ? 1.35f : 1.f, true);
		if (_themeRemaining > 0.f && _themeLaunchesLeft)
			--_themeLaunchesLeft;
		_sound(SoundKind::Launch,{x,1110.f},dynamics.style,dynamics.depthScale,grand?1.f:0.65f);
		return true;
	}

	template<typename Emit>
	void _visitGlyphPoints(unsigned glyph,bool year,const Emit &dot) const
	{
		const auto curve = [&](Vec2 a, Vec2 b, Vec2 c, Vec2 e) {
			Vec2 last=a;
			float distance=0.f;
			dot(a.x,a.y);
			for(unsigned i=1;i<=160;++i) {
				const float t=i/160.f,u=1.f-t;
				const Vec2 p{u*u*u*a.x+3*u*u*t*b.x+3*u*t*t*c.x+t*t*t*e.x,
					u*u*u*a.y+3*u*u*t*b.y+3*u*t*t*c.y+t*t*t*e.y};
				distance+=std::hypot(p.x-last.x,p.y-last.y);
				if(distance>=5.8f) {dot(p.x,p.y);distance-=5.8f;}
				last=p;
			}
		};
		const auto line = [&](Vec2 a, Vec2 b) {
			curve(a,{a.x+(b.x-a.x)/3.f,a.y+(b.y-a.y)/3.f},
				{a.x+(b.x-a.x)*2.f/3.f,a.y+(b.y-a.y)*2.f/3.f},b);
		};
		if (year) {
			const unsigned divisor = glyph==0?1000u:glyph==1?100u:glyph==2?10u:1u;
			const unsigned digit = _calendarYear/divisor%10;
			const auto oval = [&](float cy,float rx,float ry) {
				const unsigned count=static_cast<unsigned>(2.f*kPi*std::sqrt((rx*rx+ry*ry)/2.f)/5.8f);
				for(unsigned i=0;i<count;++i) {
					const float a=i*2.f*kPi/count;dot(rx*std::cos(a),cy+ry*std::sin(a));
				}
			};
			if (digit == 2) {
				curve({-25,-22},{-24,-44},{23,-43},{25,-22});
				curve({25,-22},{30,-5},{-12,13},{-25,36});
				line({-25,36},{26,36});
			} else if (digit == 0) {
				oval(0,26,36);
			} else if (digit == 1) {
				line({-16,-21},{1,-36});line({1,-36},{1,36});line({-17,36},{19,36});
			} else if (digit == 3) {
				curve({-24,-28},{27,-57},{43,-1},{-2,0});
				curve({-2,0},{44,-1},{30,57},{-25,27});
			} else if (digit == 4) {
				line({16,-36},{-26,13});line({-26,13},{27,13});line({16,-36},{16,36});
			} else if (digit == 5) {
				line({24,-36},{-22,-36});line({-22,-36},{-25,-3});
				curve({-25,-3},{34,-24},{43,51},{-25,30});
			} else if (digit == 6) {
				curve({21,-31},{-14,-54},{-27,-9},{-25,13});
				oval(14,25,22);
			} else if (digit == 7) {
				line({-26,-36},{26,-36});
				curve({26,-36},{7,-13},{-4,12},{-9,36});
			} else if (digit == 8) {
				oval(-19,22,17);oval(18,25,18);
			} else {
				oval(-14,25,22);
				curve({25,-13},{27,9},{14,54},{-21,31});
			}
		} else if (glyph == 1) {
			Vec2 previous{0,-12.f};
			float distance=0.f;
			for (unsigned i=0; i<240; ++i) {
				const float a=i*2.f*kPi/240.f;
				const float dx=30.f*std::pow(std::sin(a),3.f);
				const float dy=-2.4f*(13.f*std::cos(a)-5.f*std::cos(2.f*a)-2.f*std::cos(3.f*a)-std::cos(4.f*a));
				distance+=std::hypot(dx-previous.x,dy-previous.y);
				if(i==0 || distance>=5.8f) {dot(dx,dy);distance=0.f;}
				previous={dx,dy};
			}
		} else if (glyph == 0) {
			line({-19,-36},{19,-36}); line({0,-36},{0,36}); line({-19,36},{19,36});
		} else if (glyph == 2) {
			curve({23,-26},{6,-44},{-27,-38},{-25,-17});
			curve({-25,-17},{-23,1},{22,-4},{25,16});
			curve({25,16},{30,39},{-7,45},{-24,27});
		} else if (glyph == 3) {
			for(unsigned i=0;i<34;++i) {
				const float a=i*2.f*kPi/34.f; dot(26.f*std::cos(a),36.f*std::sin(a));
			}
		} else if (glyph == 5) {
			line({-25,-36},{-25,10});
			curve({-25,10},{-25,45},{25,45},{25,10});
			line({25,10},{25,-36});
		} else if (glyph == 4) {
			line({-24,-36},{-24,36});
			curve({24,-36},{12,-23},{-9,-7},{-24,3});
			curve({-9,-8},{2,1},{16,24},{26,36});
		}
	}

	unsigned _glyphParticleCount(unsigned glyph,bool year) const
	{
		unsigned count=0;
		_visitGlyphPoints(glyph,year,[&](float,float){count+=year?4u:1u;});
		return count;
	}

	bool _launchWordShells()
	{
		if (_particles.size()+_wordReserved>kMaxParticles) return false;
		const float hue=_unit();
		const RGB primary=_hsv(hue,.88f,1.f),accent=_hsv(hue+.16f,.80f,1.f);
		float delay=0.f;
		for(unsigned glyph=0;glyph<_wordLength;++glyph) {
		Dynamics d;
		d.style = _wordStyle;
		// Negative IDs distinguish ascending carriers from their visible glyphs.
		d.glyph = -2-static_cast<int>(glyph);
		d.child=ChildKind::Word;d.ascentFlame=true;
		d.group = ++_group;
		d.drag = 0.08f;
		d.gravity = 92.f;
		d.stageB=_hsv(hue,.76f,1.f);
		const float flight = 1.10f-delay;
		const float integral = (1.f - std::exp(-d.drag * flight)) / d.drag;
		const float vy = (695.f - 1110.f - d.gravity / d.drag * (flight - integral)) / integral;
		const float x=2155.f+(static_cast<float>(glyph)-(_wordLength-1)*.5f)*105.f;
		_addParticle({x,1110.f},{0.f,vy},{1.f,.84f,.43f},flight,1.8f,d,.85f,.55f,false,1.65f);
		_particles.back().age=-delay;
		if(glyph==0)_sound(SoundKind::Launch,_particles.back().pos,d.style,1.f,.42f);
		delay+=_range(.060f,.095f);
		}
		// Reserve this whole volley so dense lead-in flowers cannot erase it.
		const BurstStyle styles[]={BurstStyle::Peony,BurstStyle::Pistil,BurstStyle::Chrysanthemum,BurstStyle::Dahlia};
		for(unsigned i=0;i<8;++i) {
			Dynamics d;d.style=styles[i%4];d.child=ChildKind::WordCompanion;
			const bool grand=_wordStyle==BurstStyle::YearMessage&&(i==0||i==7);
			if(grand){d.style=BurstStyle::Yonshakudama;d.reservedStars=180;}
			d.wordCompanion=true;d.ascentFlame=true;d.group=++_group;
			d.drag=.08f;d.gravity=92.f;d.showLayer=2;d.showColors=2;
			d.childColor=i%2?accent:primary;d.childAccent=i%2?primary:accent;d.showThird=primary;
			const float wait=_range(.025f,.46f),flight=1.10f+_range(-.04f,.09f)-wait;
			const float integral=(1.f-std::exp(-d.drag*flight))/d.drag;
			const float x=grand?(i==0?1820.f:2490.f):1840.f+90.f*i,y=grand?550.f:570.f+75.f*(i%3);
			const float vy=(y-1110.f-d.gravity/d.drag*(flight-integral))/integral;
			_addParticle({x,1110.f},{0.f,vy},{1.f,.84f,.43f},flight,1.6f,d,.85f,.55f,false,1.65f);
			_particles.back().age=-wait;
		}
		return true;
	}

	void _explodeGlyph(const Burst &burst)
	{
		// A single smooth stroke for letters and heart, with the same spark
		// size and near-uniform sampling rather than square bitmap cells.
		const unsigned glyph = static_cast<unsigned>(burst.dynamics.glyph);
		const bool year = burst.dynamics.style == BurstStyle::YearMessage;
		if (glyph >= (year ? 4u : 6u)) return;
		Dynamics d;
		d.style = burst.dynamics.style;
		d.drag = 2.4f;
		d.gravity = 6.f;
		d.glyph = static_cast<int>(glyph);
		d.group=burst.dynamics.group;
		// One expanding star pattern, followed by a gradual gravity-led fall.
		d.motionPhase = 2.10f;
		d.colorShift=year||glyph!=1;
		d.stageA=burst.dynamics.glyphColor;d.stageB=burst.dynamics.stageB;d.stageC={1.f,.98f,.94f};
		d.colorTimeScale=.50f;
		const auto dot = [&](float x, float y) {
			d.motionRate = _range(42.f, 66.f);
			d.motionStrength = _range(-9.f, 9.f);
			const float life = _range(5.2f,5.6f);
			const float size = _range(1.05f, 1.2f);
			if (year) {
				// Broader dotted strokes, keeping visible gaps between stars.
				for (unsigned k=0;k<4;++k) {
					const float dx=k%2?1.2f:-1.2f,dy=k/2?1.2f:-1.2f;
					_addParticle(burst.pos, {(x+dx)*d.drag,(y+dy)*d.drag},
						burst.dynamics.glyphColor,life,size,d,1.f,0.08f);
				}
			} else _addParticle(burst.pos, {x*d.drag,y*d.drag}, burst.dynamics.glyphColor,
				life,size,d,1.f,0.08f);
		};
		_visitGlyphPoints(glyph,year,dot);
	}

	bool _visibleWord() const
	{
		for(const auto &d:_dynamics)if(d.glyph!=-1)return true;
		for(const auto &f:_flashes)if(f.word)return true;
		for(const auto &f:_retiredSkyFlashes)if(f.word)return true;
		return false;
	}

	void _scheduleShow(float dt)
	{
		if(_wordIndex<0&&_emissionEnabled)_wordWait-=dt;
		if (_waveActive) {
			// Finish any queued year companions under the opening fan layer;
			// do not hold the visible transition until all 24 have launched.
			if (_companionsLeft) {
				_companionClock-=dt;
				if (_companionClock<=0.f && _launch(false,true,true)) {
					--_companionsLeft;
					_companionClock=0.28f;
				}
			}
			_waveClock -= dt;
			if(highFrequencyShowActive()&&_encoreWaves&&_waveClock<=0.f&&_flowerSpace()>=(_encoreWaves==1?2*180+8*48+10:10*(48+1))) {
				_launchEncoreVolley();
				_waveShot+=10;--_encoreWaves;
				_waveClock=_range(1.0f,1.2f);
				_pickWaveStyle();
			}
			if (_waveShot < _waveMainTarget && _waveClock <= 0.f) {
				// Keep four launches together; let the preceding wave's rockets
				// finish before starting the next ordered sweep.
				if (_waveShot%7==0 || _waveShot%7==4)
					for (const auto &p : _particles) if (p.rocket) return;
				if (_launch(false,true)) {
					if (_waveShot%7==0) {
						if (!_wavePrelude) _emitShowFans();
						_wavePrelude=false;
						_emitShowExtraLayers();
					}
					++_waveShot;
					const float beat=_wavePattern>=4 ? 0.18f : _wavePattern==0 ? 0.055f : (_wavePattern==1 ? (_waveShot%2?0.055f:0.20f) : 0.12f);
					_waveClock = _waveShot%7==4 ? 1.65f : (_waveShot%7==0 ? (_waveStyle==BurstStyle::Yonshakudama?2.6f:1.1f) : beat);
					if (_waveShot%7==0) _pickWaveStyle();
				}
			}
			if (_waveShot==_waveTarget && _particles.empty() && _flashes.empty()
				&& _retiredSkyFlashes.empty() && _lights.empty()) {
				_waveActive=false;
				_waveWait=_range(160.f,210.f)*kPlaybackSpeed;
				_nextLaunch=0.2f;
				if(_waveTarget>_waveMainTarget&&_wordEmissionEnabled) {
					_wordStyle=BurstStyle::LoveMessage;_wordLength=6;
					_wordReserved=6+8*(48+1);_companionsLeft=0;
					_wordIndex=0;++_wordShowsStarted;_nextWordStyle=BurstStyle::LoveMessage;
					if(_launchWordShells())_wordIndex=6;
				}
			}
			return;
		}
		_waveWait-=dt;
		if (_wordIndex >= 0) {
			if (_wordIndex==0 && !_companionsLeft && _launchWordShells()) {
				_wordIndex=static_cast<int>(_wordLength);
			}
			if (_companionsLeft) {
				_companionClock -= dt;
				if (_companionClock <= 0.f && _launch(false,true)) {
					--_companionsLeft;
					_companionClock = 0.28f;
				}
			}
			if (_wordStyle==BurstStyle::YearMessage &&
				_wordIndex==static_cast<int>(_wordLength) && !_visibleWord()) {
				// Digits have finished; bridge immediately under the remaining
				// companion tails rather than waiting for a black sky.
				_wordIndex=-1;
				_wordWait=_range(95.f,125.f)*kPlaybackSpeed;
				_beginWaveShow(true);
				return;
			}
			if (_wordIndex == static_cast<int>(_wordLength) &&
				!_companionsLeft && _particles.empty() && _flashes.empty()
				&& _retiredSkyFlashes.empty() && _lights.empty()) {
				_wordIndex = -1;
				// Start the next interval only after the last letter and light
				// have drained, including the light-slot retirement envelope.
				_wordWait = _range(95.f, 125.f) * kPlaybackSpeed;
				_nextLaunch = 0.1f;
			}
			return;
		}
		if (!_emissionEnabled) return;
		if (_forcedStyle == BurstStyle::Random || _isMessage(_forcedStyle)) {
			const auto nextStyle=_isMessage(_forcedStyle)?_forcedStyle:_nextWordStyle;
			if (_wordEmissionEnabled && (nextStyle!=BurstStyle::YearMessage||_yearEmissionEnabled) &&
				_wordWait <= 0.f && _themeRemaining <= 0.f) {
				_wordStyle = nextStyle;
				++_wordShowsStarted;
				_nextWordStyle=BurstStyle::LoveMessage;
				_wordLength = _wordStyle == BurstStyle::YearMessage ? 4 : 6;
				_wordReserved=_wordLength+8+(_wordStyle==BurstStyle::YearMessage?2*180+6*48:8*48);
				for(unsigned glyph=0;glyph<_wordLength;++glyph)
					_wordReserved+=_glyphParticleCount(glyph,_wordStyle==BurstStyle::YearMessage);
				_companionsLeft = _wordStyle==BurstStyle::YearMessage?8:12;
				_companionClock = 0.f;
				_wordIndex = 0;
				// One carrier per glyph launches in the same tick after the final
				// companion volley; equal flight times keep the full word in sync.
				_themeRemaining = 0.f;
				_themeWait = _range(20.f, 30.f) * kPlaybackSpeed;
				_doubleLaunch = -1.f;
				return;
			}
		}
		if (_forcedStyle != BurstStyle::Random) return;
		if (_themeRemaining<=0.f && _waveEmissionEnabled && _waveWait<=0.f) {
			_beginWaveShow(false);
			return;
		}
		if (_themeRemaining > 0.f) {
			if (_themeLaunchesLeft) return;
			for (const auto &p : _particles) if (p.rocket) return;
			// Let the final flower open before switching to the next show.
			_themeRemaining -= dt;
			if (_themeRemaining <= 0.f) {
				_themeWait = _range(20.f, 30.f) * kPlaybackSpeed;
				_doubleLaunch = -1.f;
			}
		} else {
			_themeWait -= dt;
			if (_themeEmissionEnabled && _themeWait <= 0.f) {
				// Only IDs 0..14 are flower types. The phrase is never eligible.
				do {
					const unsigned pick = _next() % kRegularStyleCount;
					_themeStyle = static_cast<BurstStyle>(pick < 9 ? pick : pick < 14 ? pick + 1 : pick + 3);
				} while(_themeStyle==BurstStyle::ColorWheel);
				_themeLaunchesLeft = 8 + _next() % 3;
				_themeTarget = _themeLaunchesLeft;
				_themeRemaining = 0.6f;
			}
		}
	}

	void _beginWaveShow(bool bridge)
	{
		// Let an independently launched colour ring finish before the
		// choreographed show starts; it is not a show/companion candidate.
		for(const auto &d:_dynamics)if(d.style==BurstStyle::ColorWheel)return;
		_waveActive=true;
		_waveGrandUsed=false;
		_waveShot=0;
		_waveMainTarget=((bridge?13u:10u)+_next()%3u)*7u;
		_encoreWaves=bridge?12u+_next()%5u:0u;
		_waveTarget=_waveMainTarget+10*_encoreWaves;
		_waveClock=0.f;
		_doubleLaunch=-1.f;
		_wavePrelude=bridge;
		_waveHueIndex=-1;
		_waveUsedHues=0;
		_paletteWavesLeft=0;
		_waveLastFamily=_wavePreviousFamily=-1;
		_planShowStyles();_wavePlanIndex=0;
		_pickWaveStyle();
		if (bridge) _emitShowFans();
	}

	static int _styleFamily(BurstStyle style)
	{
		switch(style) {
		case BurstStyle::Willow:case BurstStyle::Waterfall:return 0;
		case BurstStyle::Strobe:case BurstStyle::AfterglowStrobe:case BurstStyle::LayeredBloom:return 1;
		case BurstStyle::PetalBloom:return 2;
		case BurstStyle::Heart:case BurstStyle::Ring:return 3;
		case BurstStyle::Fish:case BurstStyle::FallingLeaves:return 4;
		case BurstStyle::Yonshakudama:return 5;
		default:return 6;
		}
	}

	void _planShowStyles()
	{
		std::array<BurstStyle,18> choices{};unsigned n=0;
		for(unsigned i=0;i<kStyleCount;++i)if(i!=9&&i!=15&&i!=16&&i!=19)choices[n++]=static_cast<BurstStyle>(i);
		for(unsigned i=17;i>0;--i)std::swap(choices[i],choices[_next()%(i+1)]);
		std::array<bool,18> used{};
		unsigned attempts=0;
		const auto fill=[&](auto&&self,unsigned at)->bool {
			if(++attempts>20000)return false;
			if(at==18)return true;
			for(unsigned i=0;i<18;++i) {
				if(used[i])continue;
				const int family=_styleFamily(choices[i]);
				if(at%2==0) {
					if((at>=2&&family==_styleFamily(_wavePlan[at-2]))||(at>=4&&family==_styleFamily(_wavePlan[at-4])))continue;
				} else if(family==_styleFamily(_wavePlan[at-1])||(at>=3&&choices[i]==_wavePlan[at-2]))continue;
				used[i]=true;_wavePlan[at]=choices[i];
				unsigned counts[7]{};for(unsigned j=0;j<18;++j)if(!used[j])++counts[_styleFamily(choices[j])];
				bool possible=true;for(unsigned f=0;f<7;++f) {
					const unsigned capacity=(17-at)/2+((at%2==0&&static_cast<int>(f)!=family)?1:0);
					if(counts[f]>capacity)possible=false;
				}
				if(possible&&self(self,at+1))return true;
				used[i]=false;
			}
			return false;
		};
		if(!fill(fill,0)) {
			// Valid deterministic fallback; every eligible shape is still shown.
			_wavePlan={BurstStyle::Willow,BurstStyle::Peony,BurstStyle::Strobe,BurstStyle::Pistil,
				BurstStyle::PetalBloom,BurstStyle::Chrysanthemum,BurstStyle::Ring,BurstStyle::ThousandBloom,
				BurstStyle::Fish,BurstStyle::Crossette,BurstStyle::Waterfall,BurstStyle::Palm,
				BurstStyle::AfterglowStrobe,BurstStyle::Dahlia,BurstStyle::Heart,BurstStyle::ColorChange,
				BurstStyle::FallingLeaves,BurstStyle::LayeredBloom};
		}
	}

	void _pickWaveStyle()
	{
		if(highFrequencyShowActive()&&_waveShot==_waveMainTarget)_paletteWavesLeft=0;
		if(!_paletteWavesLeft) {
		if(_wavePaletteCursor==6) {
			const unsigned schemes[6]={0,1,1,2,3,4};
			std::copy(schemes,schemes+6,_wavePaletteBag);
			for(unsigned i=5;i>0;--i)std::swap(_wavePaletteBag[i],_wavePaletteBag[_next()%(i+1)]);
			_wavePaletteCursor=0;
		}
		const unsigned scheme=_wavePaletteBag[_wavePaletteCursor++];
		int hueIndex;
		if(_waveHueIndex<0) {
			// Separate complete shows, then travel through the palette in
			// one direction so neighbouring waves cannot bounce pink/red.
			do {hueIndex=static_cast<int>(_next()%12);}
			while(_lastShowHue>=0&&(std::min)(std::abs(hueIndex-_lastShowHue),
				12-std::abs(hueIndex-_lastShowHue))<3);
			_lastShowHue=hueIndex;
			_waveHueDirection=1;
		} else {
			if(_waveUsedHues==0xfffu)_waveUsedHues=1u<<_waveHueIndex;
			const int step=2;
			hueIndex=(_waveHueIndex+12+step*_waveHueDirection)%12;
		}
		_waveUsedHues|=1u<<hueIndex;
		_waveHueIndex=hueIndex;
		const float hue=(hueIndex+_range(-0.15f,0.15f))/12.f;
		_wavePrimary=_hsv(hue,0.88f,1.f);
		_waveColors=scheme==0?1u:scheme==3?3u:2u;
		_waveAccent=scheme==0 ? _wavePrimary : scheme==4 ? _hsv(hue,.07f,1.f) :
			_hsv(hue+(scheme==1?.16f:scheme==2?-.18f:-.12f),0.90f,1.f);
		_waveThird=scheme==3 ? _hsv(hue+.12f,0.86f,1.f) : _wavePrimary;
		_paletteWavesLeft=highFrequencyShowActive()?4:2;
		}
		--_paletteWavesLeft;
		static const BurstStyle upper[]={BurstStyle::Willow,BurstStyle::Chrysanthemum,
			BurstStyle::Pistil,BurstStyle::Strobe,BurstStyle::Waterfall,BurstStyle::ColorChange,BurstStyle::AfterglowStrobe,
			BurstStyle::LayeredBloom,BurstStyle::PetalBloom};
		static const BurstStyle middle[]={BurstStyle::Peony,BurstStyle::Ring,BurstStyle::Dahlia,
			BurstStyle::Heart,BurstStyle::Strobe,BurstStyle::Fish};
		do {_waveStyle=upper[_next()%9];}
		while(_styleFamily(_waveStyle)==_waveLastFamily||_styleFamily(_waveStyle)==_wavePreviousFamily);
		const auto oldMid=_waveMidStyle;
		do {_waveMidStyle=middle[_next()%6];}
		while(_waveMidStyle==oldMid||_styleFamily(_waveMidStyle)==_styleFamily(_waveStyle));
		_wavePattern=_next()%6;
		if(_wavePlanIndex<18) {
			_waveStyle=_wavePlan[_wavePlanIndex++];_waveMidStyle=_wavePlan[_wavePlanIndex++];
		}
		if(_waveShot+7==_waveMainTarget)_waveStyle=BurstStyle::Yonshakudama;
		if(_waveStyle==BurstStyle::Yonshakudama) {
			_waveGrandUsed=true;_wavePattern=4+_next()%2;
			_wavePrimary={1.f,.82f,.24f};_waveAccent={1.f,.72f,.12f};_waveThird={1.f,.94f,.62f};
			_waveColors=3;_paletteWavesLeft=1;
		}
		_wavePreviousFamily=_waveLastFamily;_waveLastFamily=_styleFamily(_waveStyle);
	}

	void _launchEncoreVolley()
	{
		const bool finale=_encoreWaves==1;
		_wordReserved+=finale?2*180+8*48+10:10*(48+1);
		const BurstStyle a=_waveStyle==BurstStyle::Yonshakudama?BurstStyle::Chrysanthemum:_waveStyle,b=_waveMidStyle;
		const float flight=_range(.75f,.90f);
		for(unsigned i=0;i<10;++i) {
			Dynamics d;d.style=i%3?a:b;d.child=ChildKind::WordCompanion;
			const bool grand=finale&&(i==0||i==9);
			if(grand){d.style=BurstStyle::Yonshakudama;d.reservedStars=180;}
			d.wordCompanion=true;d.ascentFlame=true;d.group=++_group;
			d.drag=.08f;d.gravity=92.f;d.showLayer=2;d.showColors=_waveColors;
			d.childColor=_wavePrimary;d.childAccent=_waveAccent;d.showThird=_waveThird;
			if(finale){d.childColor={1.f,.82f,.24f};d.childAccent={1.f,.72f,.12f};d.showThird={1.f,.94f,.62f};}
			const float x=1820.f+72.f*i+_range(-20.f,20.f),y=grand?550.f:_range(480.f,770.f);
			const float integral=(1.f-std::exp(-d.drag*flight))/d.drag;
			const float vy=(y-1110.f-d.gravity/d.drag*(flight-integral))/integral;
			_addParticle({x,1110.f},{0.f,vy},{1.f,.84f,.43f},flight,1.6f,d,.85f,.55f,false,1.65f);
			_sound(SoundKind::Launch,{x,1110.f},d.style,1.f,.42f);
		}
	}

	void _emitShowFans()
	{
		_sound(SoundKind::Launch,{2150.f,1030.f},BurstStyle::Palm,1.f,0.35f);
		// Low fan-shaped comets form a separate layer beneath the aerial rows.
		const unsigned fans=_wavePattern==1?3:5;
		const RGB fanColor=_wavePrimary;
		for(unsigned fan=0;fan<fans;++fan) for(unsigned ray=0;ray<13;++ray) {
			Dynamics d; d.drag=0.48f; d.gravity=100.f; d.curvedTrail=true;
			const float angle=-kPi*0.5f+(static_cast<float>(ray)-6.f)*(_wavePattern==3?0.09f:0.14f);
			const float speed=345.f+20.f*std::sin(ray*kPi/12.f);
			_addParticle({1770.f+760.f*fan/(fans-1),1030.f},{std::cos(angle)*speed,std::sin(angle)*speed},
				fanColor,
				_range(2.6f,3.f),_range(1.65f,2.05f),d,1.15f,1.8f,false,1.75f);
		}
	}

	void _emitShowExtraLayers()
	{
		// These lightweight comet stars use the existing delayed-child path.
		// They stay in the same particle budget as the fan and large shells.
		const auto comet = [&](Vec2 from, Vec2 to, float flight, unsigned layer, unsigned group) {
			Dynamics d;
			d.drag=0.12f; d.gravity=80.f; d.ascentFlame=true;
			d.child=ChildKind::Flower; d.showLayer=layer;
			d.childCount=layer==3 ? 24 : 20;
			d.childRadius=layer==3 ? 48.f : 34.f;
			d.depthScale=layer==3 ? 0.65f : 0.85f;
			d.childColor=layer==3 ? _waveAccent : _wavePrimary;
			d.childAccent=layer==3 ? _wavePrimary : _waveAccent;
			d.group=group;
			const float integral=(1.f-std::exp(-d.drag*flight))/d.drag;
			const Vec2 velocity{(to.x-from.x)/integral,
				(to.y-from.y-d.gravity/d.drag*(flight-integral))/integral};
			// The lift burns with a hot flame and short ember trail. Its
			// eventual flower colour is kept separately in childColor.
			_addParticle(from,velocity,{1.f,.84f,.43f},flight,layer==3 ? 1.f : 1.35f,
				d,layer==3 ? 0.6f : 0.85f,.45f,false,1.65f);
		};
		const unsigned farGroup=++_group, crossGroup=++_group;
		for(unsigned i=0;i<4;++i) {
			const float x=1850.f+210.f*i;
			comet({x,1060.f},{x+(_wavePattern%2?35.f:-35.f),575.f+15.f*(i%2)},
				1.8f+0.05f*i,3,farGroup);
		}
		// Four X-shaped pairs, each followed by small coloured blossoms.
		for(unsigned pair=0;pair<4;++pair) {
			const float x=1870.f+190.f*pair;
			const float flight=1.25f+0.10f*pair;
			comet({x-130.f,1060.f},{x+130.f,740.f},flight,4,crossGroup);
			comet({x+130.f,1060.f},{x-130.f,740.f},flight,4,crossGroup);
		}
	}

	static Vec2 _heartContour(float fraction)
	{
		struct Outline {
			std::array<Vec2,257> point{};
			std::array<float,257> distance{};
			Outline() {
				for(unsigned i=0;i<=256;++i) {
					const float a=i*2.f*kPi/256.f,s=std::sin(a);
					point[i]={s*s*s,-(13.f*std::cos(a)-5.f*std::cos(2.f*a)-2.f*std::cos(3.f*a)-std::cos(4.f*a))/16.f};
					if(i)distance[i]=distance[i-1]+std::hypot(point[i].x-point[i-1].x,point[i].y-point[i-1].y);
				}
			}
		};
		static const Outline outline;
		const float wanted=std::clamp(fraction,0.f,.999999f)*outline.distance.back();
		const unsigned end=static_cast<unsigned>(std::upper_bound(outline.distance.begin(),outline.distance.end(),wanted)-outline.distance.begin());
		const unsigned first=end-1;
		const float blend=(wanted-outline.distance[first])/(outline.distance[end]-outline.distance[first]);
		return {outline.point[first].x+(outline.point[end].x-outline.point[first].x)*blend,
			outline.point[first].y+(outline.point[end].y-outline.point[first].y)*blend};
	}

	static RGB _wheelColor(float hue,float age,RGB start)
	{
		const auto c=_hsv(hue-(std::max)(0.f,age-.25f)*.50f,.94f,1.f);
		float t=std::clamp((age-.18f)/.4f,0.f,1.f);t=t*t*(3.f-2.f*t);
		return {start.r+(c.r-start.r)*t,start.g+(c.g-start.g)*t,start.b+(c.b-start.b)*t};
	}

	static RGB _evolved(RGB a,RGB b,RGB c,float age,float offset=0.f)
	{
		const auto smooth=[](float x){x=std::clamp(x,0.f,1.f);return x*x*(3.f-2.f*x);};
		const float u=smooth((age-0.70f-offset)/0.50f),v=smooth((age-1.70f-offset)/0.60f);
		RGB m{a.r+(b.r-a.r)*u,a.g+(b.g-a.g)*u,a.b+(b.b-a.b)*u};
		return {m.r+(c.r-m.r)*v,m.g+(c.g-m.g)*v,m.b+(c.b-m.b)*v};
	}

	void _applyVariant(Dynamics &d,RGB color,float &life)
	{
		if(d.child!=ChildKind::None)return;
		if(d.variant==BurstVariant::Twinkle||d.variant==BurstVariant::Reignite) {
			d.blinkPhase=_range(0.f,2.f*kPi);
			d.blinkRate=d.variant==BurstVariant::Twinkle?_range(3.3f,5.6f):_range(2.8f,4.4f);
			d.twinkleFloor=.28f;
			if(d.variant==BurstVariant::Reignite)life=(std::max)(life,_range(2.4f,2.65f));
		} else if(d.variant==BurstVariant::ColorShift) {
			d.colorShift=true;d.colorTimeScale=3.2f/life;
			d.stageA=color;
			d.stageB={.55f*color.r+.45f*color.b,.55f*color.g+.45f*color.r,.55f*color.b+.45f*color.g};
			d.stageC=color.b>color.r?RGB{.88f,.95f,1.f}:RGB{1.f,.96f,.88f};
			d.colorOffset=_range(-.1f,.1f);
		}
	}

	static void _setFlashVariant(Flash &f,BurstVariant variant)
	{
		if(variant==BurstVariant::Reignite){f.lateBlink=true;f.scaledReignite=true;}
		if(variant==BurstVariant::ColorShift) {
			f.colorShift=true;f.colorTimeScale=3.2f/f.lifetime;f.stageA=f.color;
			f.stageB={.55f*f.color.r+.45f*f.color.b,.55f*f.color.g+.45f*f.color.r,.55f*f.color.b+.45f*f.color.g};
			f.stageC=f.color.b>f.color.r?RGB{.88f,.95f,1.f}:RGB{1.f,.96f,.88f};
		}
	}

	static float _flashIgnition(const Flash &flash)
	{
		const float t=(std::max)(0.f,1.f-flash.age/.11f);
		return flash.amplitude*t*t*(flash.secondary?.35f:1.f);
	}

	static float _flashIntensity(const Flash &flash)
	{
		// The environment is lit by the opening flower, not the rising rocket.
		// Reach full strength after the spokes have become visibly separated,
		// then decay over the same lifetime as that flower's sparks.
		const float attack = (std::min)(1.f, flash.age / (flash.secondary ? 0.08f : 0.18f));
		const float bloom = attack * attack * (3.f - 2.f * attack);
		const float fade = (std::max)(0.f, 1.f - flash.age / flash.lifetime);
		float pulse=1.f;
		const float blinkAge=flash.age;
		if(flash.scaledReignite) {
			const float progress=flash.age/flash.lifetime;
			float warmth=std::clamp((flash.age-flash.lifetime*.55f)/.30f,0.f,1.f);warmth=warmth*warmth*(3.f-2.f*warmth);
			pulse=progress<.55f?std::clamp(1.f-(progress-.18f)/.24f,.03f,1.f):
				.03f+warmth*(.25f+.18f*std::pow(.5f+.5f*std::sin((flash.age-flash.lifetime*.55f)*2.f*kPi*2.6f),2.f));
		} else if(flash.lateBlink&&blinkAge>0.35f) {
			if(blinkAge<1.4f)pulse=(std::max)(0.035f,1.f-(blinkAge-0.35f)/0.6f);
			else {
				float warmth=std::clamp((blinkAge-1.4f)/.30f,0.f,1.f);warmth=warmth*warmth*(3.f-2.f*warmth);
				pulse=.035f+warmth*(.245f+.18f*std::pow(.5f+.5f*std::sin((blinkAge-1.4f)*2.f*kPi*2.6f),2.f));
			}
		}
		const float second=flash.doubleBloom?.28f*std::exp(-std::pow((flash.age-.95f)/.22f,2.f)):0.f;
		return flash.amplitude * (0.30f + 0.70f * bloom+second) * std::pow(fade, 1.15f)*pulse;
	}

	void _addFlash(Vec2 pos, RGB color, float amplitude, float radius, float lifetime,
		std::uint32_t group, bool secondary = false)
	{
		amplitude = (std::min)(1.f, amplitude);
		if (secondary) {
			for (auto &flash : _flashes) {
				if (!flash.secondary || flash.group != group)
					continue;
				// The many small blossoms contribute to one local light group.
				// This retains the parent flower and prevents light-slot thrash.
				const float weight = 1.f / static_cast<float>(++flash.samples);
				flash.pos.x += (pos.x - flash.pos.x) * weight;
				flash.pos.y += (pos.y - flash.pos.y) * weight;
				flash.color.r += (color.r - flash.color.r) * weight;
				flash.color.g += (color.g - flash.color.g) * weight;
				flash.color.b += (color.b - flash.color.b) * weight;
				flash.amplitude = (std::min)(0.65f, (std::max)(flash.amplitude, amplitude) + 0.012f);
				flash.radius = (std::max)(flash.radius, radius);
				flash.age = (std::min)(flash.age, 0.08f);
				flash.lifetime = (std::max)(flash.lifetime, lifetime);
				return;
			}
		}
		const Flash fresh{pos, color, 0.f, amplitude, radius, lifetime, group, secondary, 1, ++_nextFlashId};
		if (_flashes.size() < kMaxLights) {
			_flashes.push_back(fresh);
			return;
		}
		Flash *candidate = nullptr;
		float weakest = 100.f;
		for (auto &flash : _flashes) {
			if (flash.group == group && !flash.secondary)
				continue;
			const float score = _flashIntensity(flash) * (flash.secondary ? 0.65f : 1.f);
			if (score < weakest) {
				candidate = &flash;
				weakest = score;
			}
		}
		if (candidate && _retiredSkyFlashes.size() < kMaxRetiredSkyGlows) {
			// Losing an environment-light slot must not extinguish the visible
			// bloom. Keep its original age, colour evolution and natural decay.
			_retiredSkyFlashes.push_back(*candidate);
			*candidate = fresh;
		}
		// At the exceptional hard cap, omit the new light rather than popping
		// any existing visible source. Its particles still render normally.
	}

	void _explode(const Burst &burst)
	{
		const Vec2 pos = burst.pos;
		const Dynamics parent = burst.dynamics;
		const float depth = parent.depthScale, brightness = burst.brightness;
		const BurstStyle style = parent.style;
		_lastStyle = style;
		++_burstCount;
		if (_isMessage(style)) {
			const bool year=style==BurstStyle::YearMessage;
			const int glyph=-2-parent.glyph;
			if(glyph<0||glyph>=(year?4:6))return;
			_sound(SoundKind::Burst,pos,style,1.f,.9f/std::sqrt(year?4.f:6.f));
			auto part=burst;part.dynamics.glyph=glyph;
			part.dynamics.glyphColor=!year&&glyph==1?RGB{1.f,.025f,.055f}:RGB{1.f,1.f,1.f};
			_explodeGlyph(part);
			_addFlash(pos,part.dynamics.glyphColor,year?.14f:glyph==1?.16f:.12f,300.f,5.6f,parent.group);
			for(auto&f:_flashes)if(f.id==_nextFlashId){f.word=true;f.colorShift=year||glyph!=1;
				f.stageA=part.dynamics.glyphColor;f.stageB=parent.stageB;f.stageC={1.f,.98f,.94f};f.colorTimeScale=.50f;}
			return;
		}
		const bool grand = style == BurstStyle::Yonshakudama;
		BurstVariant variant=BurstVariant::Plain;
		if(static_cast<unsigned>(style)<=14&&style!=BurstStyle::Strobe) {
			variant=_forcedVariant;
			if(_forcedStyle==BurstStyle::Random&&variant==BurstVariant::Plain) {
				const unsigned roll=_next()%8;
				variant=roll<4?BurstVariant::Plain:roll<6?BurstVariant::Twinkle:roll==6?BurstVariant::Reignite:BurstVariant::ColorShift;
			}
			if((style==BurstStyle::ThousandBloom||style==BurstStyle::Crossette)&&variant==BurstVariant::Reignite)
				variant=BurstVariant::Twinkle;
		}
		const float sizeChoice = _unit();
		const float baseRadius = parent.wordCompanion ? 125.f : parent.showLayer ? (parent.showLayer==1 ? 200.f : 85.f) : sizeChoice < 0.28f ? _range(55.f, 80.f) :
			(sizeChoice < 0.78f ? _range(90.f, 130.f) : _range(150.f, 180.f));
		const float radius = grand ? _range(300.f, 380.f) :
			baseRadius * depth * (style == BurstStyle::Heart ? 0.65f : 1.f);
		Palette palette = _palette(static_cast<unsigned>(style));
		if(style==BurstStyle::ColorChange)
			palette={{{1.f,.64f,.18f},{.34f,.38f,1.f},{1.f,.97f,.9f}},2};
		if(style==BurstStyle::ColorWheel)
			palette={{{1.f,.64f,.19f},{1.f,.95f,.78f},{1.f,.64f,.19f}},2};
		if(style==BurstStyle::LayeredBloom) {
			palette.count=(std::min)(palette.count,2u);
			if(_next()%6==0)palette={{{.88f,.95f,1.f},{1.f,.60f,.28f},{.6f,.45f,1.f}},2};
		}
		if(style==BurstStyle::PetalBloom)
			palette={{{1.f,.66f,.23f},{1.f,.92f,.68f},{1.f,.66f,.23f}},2};
		// A two-shell flower uses precisely two visible colours; do not emit
		// a third light with no corresponding sparks.
		if (style == BurstStyle::Pistil)
			palette.count = (std::min)(palette.count, 2u);
		if (grand)
			palette = {{{1.f, 0.82f, 0.42f}, {1.f, 0.64f, 0.2f}, {1.f, 0.93f, 0.68f}}, 3};
		if (parent.showLayer) palette = {{parent.childColor,parent.childAccent,parent.showThird},parent.showColors};
		unsigned count = static_cast<unsigned>(55.f + baseRadius * 1.05f);
		if (style == BurstStyle::ThousandBloom)
			count = 36 + _next() % 17;
		if (style == BurstStyle::Crossette)
			count = 12 + _next() % 7;
		if (style == BurstStyle::Palm)
			count = 6 + _next() % 4;
		if (style == BurstStyle::Ring)
			count = 76 + _next() % 37;
		if (grand)
			count = 280 + _next() % 81;
		if (style == BurstStyle::Dahlia) count = 28 + _next() % 13;
		if (style == BurstStyle::Fish) count = 36 + _next() % 17;
		if (style == BurstStyle::FallingLeaves) count = 48 + _next() % 25;
		if (style == BurstStyle::Waterfall) {
			count = 92 + _next() % 37;
			palette = {{{0.8f,0.88f,1.f},{1.f,0.91f,0.64f},{1.f,1.f,1.f}},2};
		}
		if (style == BurstStyle::Heart) {
			count = 56;
			palette = {{{1.f,0.18f,0.36f},{1.f,0.52f,0.68f},{1.f,0.75f,0.85f}},2};
		}
		if(style==BurstStyle::ColorWheel)count=144;
		if(style==BurstStyle::LayeredBloom)count=252;
		if(style==BurstStyle::PetalBloom)count=72;
		if (parent.showLayer) {
			count=parent.showLayer==1 ? (grand?160:style==BurstStyle::LayeredBloom?192:128) : 60;
			palette={{parent.childColor,parent.childAccent,parent.showThird},parent.showColors};
		}
		if(style==BurstStyle::Heart)count=(std::min)(count,56u);
		// Under the shared particle cap, distribute the available stars over
		// the whole flower instead of truncating the last angular sectors.
		count = parent.wordCompanion ? (std::min)(parent.reservedStars,static_cast<unsigned>(kMaxParticles-_particles.size())) : (std::min)(count, _flowerSpace());
		// Giant shells always retain the requested gold, including themed shows.
		if(grand)palette={{{1.f,.82f,.24f},{1.f,.72f,.12f},{1.f,.94f,.62f}},3};
		if (count < 4)
			return;
		const float rotation = _range(0.f, 2.f * kPi);
		const float petalTilt=style==BurstStyle::PetalBloom ? _range(-kPi/18.f,kPi/18.f) : 0.f;
		const unsigned petals=style==BurstStyle::PetalBloom?18+_next()%5:20;
		std::array<float,22> petalAngle{},petalRadius{},petalDrag{},petalLift{},petalGravity{};
		if(style==BurstStyle::PetalBloom)for(unsigned j=0;j<petals;++j) {
			petalAngle[j]=rotation+(j+_range(-.16f,.16f))*2.f*kPi/petals;
			petalRadius[j]=_range(.88f,1.08f);petalDrag[j]=_range(1.6f,1.95f);
			petalLift[j]=_range(.98f,1.10f);petalGravity[j]=_range(.96f,1.12f);
		}
		const float speed = radius * (style == BurstStyle::Willow ? 0.95f :
			(style == BurstStyle::Palm ? 0.95f : (grand ? 0.55f : 1.3f)));
		const float ringAspect = _range(0.48f, 0.78f);
		const bool saturn = style == BurstStyle::Ring && _unit() < 0.5f;
		float flashLifetime = 2.05f;
		if (style == BurstStyle::Willow) flashLifetime = 2.65f;
		if (style == BurstStyle::Strobe) flashLifetime = 3.f;
		if (style == BurstStyle::ThousandBloom || style == BurstStyle::Crossette) flashLifetime = 2.25f;
		if (style == BurstStyle::Palm) flashLifetime = 3.25f;
		if (style == BurstStyle::Ring) flashLifetime = 2.5f;
		if (grand) flashLifetime = _range(4.5f, 4.8f);
		if (style == BurstStyle::Dahlia) flashLifetime = 2.5f;
		if (style == BurstStyle::Fish) flashLifetime = 2.2f;
		if (style == BurstStyle::FallingLeaves) flashLifetime = 3.1f;
		if (style == BurstStyle::Waterfall) flashLifetime = 3.2f;
		if (style == BurstStyle::Heart) flashLifetime = 2.3f;
		if (parent.showLayer==1 && !grand) flashLifetime = 3.3f;
		if(style==BurstStyle::ColorChange||style==BurstStyle::AfterglowStrobe)flashLifetime=3.2f;
		if(style==BurstStyle::ColorWheel)flashLifetime=3.35f;
		if(style==BurstStyle::LayeredBloom)flashLifetime=3.2f;
		if(style==BurstStyle::PetalBloom)flashLifetime=1.95f;
		if(variant==BurstVariant::Reignite)flashLifetime=(std::max)(flashLifetime,2.65f);
		_sound(SoundKind::Burst,pos,style,depth,grand?1.5f:(std::clamp)(radius/140.f,0.35f,1.25f),variant,flashLifetime/kPlaybackSpeed);

		for (unsigned i = 0; i < count; ++i) {
			const float fraction = static_cast<float>(i) / static_cast<float>(count);
			float angle = rotation + fraction * 2.f * kPi + _range(-0.025f, 0.025f);
			const bool inner = style == BurstStyle::Pistil && i % 3 == 0;
			float projectedDepth = _range(-0.96f, 0.96f);
			if(style==BurstStyle::Dahlia)
				projectedDepth=-.96f+1.92f*std::fmod(i*.618034f+rotation/(2.f*kPi),1.f);
			float shell = inner ? _range(0.42f, 0.57f) :
				(style == BurstStyle::Willow ? _range(0.48f, 1.f) :
				(style == BurstStyle::Peony || style == BurstStyle::Strobe ?
					std::sqrt(1.f - projectedDepth * projectedDepth) : _range(0.78f, 1.f)));
			unsigned colorIndex = ((i*2654435761u)>>24)%palette.count;
			if (style == BurstStyle::Pistil && palette.count > 1)
				colorIndex = inner ? 1 : 0;
			float life = style == BurstStyle::Willow ? _range(1.9f, 2.65f) : _range(1.25f, 2.05f);
			float size = _range(0.75f, 1.45f) * depth, trail = 1.f;
			Dynamics dynamics;
			dynamics.depthScale = depth;
			dynamics.group = parent.group;
			dynamics.wordCompanion=parent.wordCompanion;
			dynamics.gravity = 37.f * depth;
			dynamics.style = style;
			dynamics.variant=variant;
			if (style == BurstStyle::Willow) {
				dynamics.drag = 0.8f;
				dynamics.gravity = 43.f * depth;
				dynamics.curvedTrail = true;
				trail = 1.85f;
			}
			if (parent.showLayer==1 && style==BurstStyle::Willow) {
				const bool core=i%4==0;
				shell=core ? _range(0.38f,0.64f) : _range(0.82f,1.f);
				colorIndex=core ? 1u : (palette.count==3&&i%5==0?2u:0u);
				life=_range(2.85f,3.3f);
				dynamics.drag=0.64f;
				dynamics.gravity=52.f;
				trail=2.15f;
			}
			if (style == BurstStyle::Chrysanthemum) {
				// Long radial spokes, with a few stars along each ray.
				angle = rotation + fraction * 2.f * kPi + _range(-0.014f, 0.014f);
				shell = _range(0.55f, 1.f);
				trail = 1.7f;
			}
			if (style == BurstStyle::Strobe) {
				dynamics.blinkPhase = _range(0.f, 2.f * kPi);
				dynamics.blinkRate = _range(3.3f, 5.6f);
				dynamics.drag = 0.95f;
				dynamics.gravity = 28.f * depth;
				life = _range(2.2f, 3.f);
				trail = 0.3f;
			}
			if (style == BurstStyle::ThousandBloom) {
				shell *= 0.65f;
				life = _range(1.4f, 1.9f);
				trail = 0.65f;
			}
			if (style == BurstStyle::Crossette) {
				life = _range(0.55f, 0.8f);
				dynamics.child = ChildKind::Cross;
				dynamics.childRadius = _range(24.f, 38.f) * depth;
				dynamics.childCount = 4;
				dynamics.childColor = palette.color[colorIndex];
				dynamics.childAccent = dynamics.childColor;
				dynamics.drag = 0.65f;
				size = _range(1.5f, 2.f) * depth;
				trail = 2.2f;
			}
			if (style == BurstStyle::Palm) {
				angle = -kPi + (static_cast<float>(i) + 0.5f) / count * kPi + _range(-0.07f, 0.07f);
				shell = _range(0.8f, 1.f);
				life = _range(2.8f, 3.25f);
				dynamics.drag = 0.62f;
				dynamics.gravity = 65.f * depth;
				dynamics.curvedTrail = true;
				size = _range(2.2f, 3.2f) * depth;
				trail = 2.5f;
			}
			if (style == BurstStyle::Ring) {
				shell = _range(0.97f, 1.03f);
				life = _range(2.2f, 2.5f);
				dynamics.gravity = 24.f * depth;
				trail = 0.55f;
			}
			if (grand) {
				// A large golden crown: irregular spherical expansion, then
				// long continuous arcs and hanging gold rain, not rigid rings.
				shell = i % 5 == 0 ? _range(0.35f, 0.67f) : _range(0.74f, 1.f);
				colorIndex = i % 11 == 0 ? 2u : (i % 3 == 0 ? 1u : 0u);
				life = _range(4.2f, flashLifetime);
				dynamics.drag = _range(0.44f, 0.55f);
				dynamics.gravity = _range(40.f, 48.f);
				dynamics.curvedTrail = true;
				size = _range(1.05f, 1.6f);
				trail = 2.1f;
			}
			if (style == BurstStyle::Dahlia) {
				shell = std::sqrt(1.f-projectedDepth*projectedDepth)*_range(1.12f,1.4f);
				if(i%4==0)shell*=.65f;
				life = _range(2.2f,2.5f);
				size = _range(2.4f,3.4f) * depth;
				dynamics.drag = 0.75f;
				dynamics.gravity = 28.f * depth;
				trail = 0.22f;
			}
			if (style == BurstStyle::Fish) {
				shell = _range(0.55f,0.8f);
				life = _range(1.9f,2.2f);
				size = _range(1.25f,1.7f) * depth;
				dynamics.drag = 0.28f;
				dynamics.gravity = 10.f * depth;
				dynamics.curvedTrail = true;
				dynamics.motionPhase = _range(0.f,2.f*kPi);
				dynamics.motionRate = _range(4.f,7.f);
				dynamics.motionStrength = _range(2.2f,3.8f);
				trail = 0.35f;
			}
			if (style == BurstStyle::FallingLeaves) {
				shell = _range(0.55f,0.95f);
				life = _range(2.7f,3.1f);
				size = _range(1.1f,1.7f) * depth;
				dynamics.drag = 1.1f;
				dynamics.gravity = 22.f * depth;
				dynamics.motionPhase = _range(0.f,2.f*kPi);
				dynamics.motionRate = _range(3.2f,5.1f);
				dynamics.motionStrength = _range(42.f,78.f) * depth;
				dynamics.blinkPhase = _range(0.f,2.f*kPi);
				dynamics.blinkRate = _range(1.2f,1.8f);
				dynamics.twinkleFloor = 0.58f;
				trail = 0.25f;
			}
			if (style == BurstStyle::Waterfall) {
				angle = -kPi + fraction*kPi;
				shell = _range(0.32f,0.65f);
				life = _range(2.8f,3.2f);
				dynamics.drag = 0.7f;
				dynamics.gravity = 88.f * depth;
				dynamics.curvedTrail = true;
				size = _range(0.8f,1.15f) * depth;
				trail = 2.4f;
			}
			if (style == BurstStyle::Heart) {
				life = _range(2.15f,2.3f);
				dynamics.motionPhase = 0.8f;
				dynamics.motionRate = _range(70.f,95.f)*depth;
				dynamics.motionStrength = _range(-8.f,8.f)*depth;
				dynamics.drag = 0.8f;
				dynamics.gravity = 18.f * depth;
				size = 1.35f * depth;
				trail = 0.18f;
				colorIndex = i % 9 == 0 ? 1u : 0u;
			}
			if(style==BurstStyle::ColorChange||style==BurstStyle::AfterglowStrobe) {
				life=style==BurstStyle::AfterglowStrobe?_range(2.85f,3.35f):3.2f;
				dynamics.drag=.75f;dynamics.gravity=40.f*depth;
				dynamics.curvedTrail=true;trail=style==BurstStyle::ColorChange?1.6f:.65f;
				if(style==BurstStyle::ColorChange) {
					const bool changingCore=i%3==0;
					colorIndex=changingCore?(std::min)(1u,palette.count-1):0u;
					if(changingCore)shell*=.52f;
					dynamics.colorShift=true;dynamics.stageA=palette.color[colorIndex];
					const auto a=dynamics.stageA;
					dynamics.stageB=parent.showLayer ? RGB{.78f*a.r+.22f*a.b,.78f*a.g+.22f*a.r,.78f*a.b+.22f*a.g} :
						(colorIndex==0?RGB{1.f,.20f,.045f}:RGB{.72f,.28f,1.f});
					dynamics.stageC={1.f,.98f,.92f};
					dynamics.colorOffset=_range(-.12f,.12f);
				} else {dynamics.blinkPhase=_range(0.f,2.f*kPi);dynamics.blinkRate=_range(2.4f,3.6f);size=_range(1.6f,2.1f)*depth;}
			}
			if(style==BurstStyle::ColorWheel) {
				const unsigned coreCount=count/4;
				const bool core=i<coreCount;
				const unsigned ringIndex=core?i:i-coreCount,ringCount=core?coreCount:count-coreCount;
				shell=core?_range(.18f,.40f):_range(.95f,1.05f);
				angle=rotation+(ringIndex+_range(-.18f,.18f))*2.f*kPi/ringCount;
				colorIndex=core?1u:0u;
				life=core?_range(1.9f,2.3f):_range(3.15f,3.35f);
				size=(core?.9f:_range(1.95f,2.25f))*depth;trail=core?.35f:1.7f;
				dynamics.drag=.72f;dynamics.gravity=18.f*depth;dynamics.curvedTrail=true;
				dynamics.trailSamples=core?5u:24u;
				dynamics.colorWheel=!core;dynamics.wheelHue=angle/(2.f*kPi);
				dynamics.stageA=core?RGB{1.f,.95f,.78f}:RGB{1.f,.64f,.19f};
				palette.color[colorIndex]=dynamics.stageA;
			}
			if(style==BurstStyle::LayeredBloom) {
				const unsigned arms=(std::min)(10u,count/8),innerCount=count/3;
				const bool branch=i<arms,outer=i>=arms+innerCount;
				if(branch)angle=rotation+(i+_range(-.15f,.15f))*2.f*kPi/arms;
				else if(outer)angle=rotation+(i-arms-innerCount+_range(-.35f,.35f))*2.f*kPi/(count-arms-innerCount);
				else angle=rotation+(i-arms+_range(-.35f,.35f))*2.f*kPi/innerCount;
				shell=branch?_range(1.1f,1.3f):outer?_range(.76f,.91f):_range(.34f,.46f);
				if(!branch)shell*=std::sqrt(1.f-projectedDepth*projectedDepth)/(1.f-.14f*projectedDepth);
				size=(branch?_range(1.9f,2.35f):_range(1.10f,1.65f))*depth;
				trail=branch?1.8f:.015f;life=_range(2.75f,3.35f);
				dynamics.drag=_range(.74f,.86f);dynamics.gravity=22.f*depth;dynamics.curvedTrail=branch;
				dynamics.trailEmission=branch?1.f:0.f;
				dynamics.revealAt=branch?0.f:outer?_range(.70f,1.02f):_range(.02f,.12f);
				dynamics.blinkPhase=_range(0.f,2.f*kPi);dynamics.blinkRate=_range(2.6f,3.8f);
				colorIndex=branch?i%palette.count:(!outer&&palette.count>1?1:0);
			}
			if(style==BurstStyle::PetalBloom) {
				const unsigned petal=i%petals,bundle=i/petals;
				const float spread=(static_cast<float>(bundle)-static_cast<float>((count+petals-1)/petals-1)*.5f);
				angle=petalAngle[petal]+spread*.032f+_range(-.012f,.012f);
				shell=petalRadius[petal]*(1.f+spread*.018f+_range(-.015f,.015f));
				life=_range(1.65f,1.95f);size=_range(1.4f,1.9f)*depth;trail=1.7f;
				dynamics.drag=.60f;dynamics.gravity=46.f*depth;dynamics.curvedTrail=true;
				dynamics.trailSamples=18;dynamics.trailEmission=.65f;
				dynamics.petalOrigin=pos;
				dynamics.petalTilt=petalTilt;
				dynamics.motionPhase=angle;
				dynamics.motionRate=petalDrag[petal]*_range(.97f,1.03f);
				dynamics.motionStrength=radius*shell*.62f;
				dynamics.petalLift=petalLift[petal]+spread*.018f;
				dynamics.petalGravity=petalGravity[petal];
			}

			_applyVariant(dynamics,palette.color[colorIndex],life);
			float facingBrightness=1.f;
			if(style==BurstStyle::LayeredBloom&&trail<.1f) {
				const float front=(projectedDepth+1.f)*.5f;
				facingBrightness=.52f+.55f*front;size*=.80f+.32f*front;
			}
			const bool spherical=style==BurstStyle::Peony||style==BurstStyle::Pistil||
				style==BurstStyle::Chrysanthemum||style==BurstStyle::Strobe||
				style==BurstStyle::Willow||style==BurstStyle::Dahlia||
				style==BurstStyle::ColorChange||style==BurstStyle::AfterglowStrobe||
				style==BurstStyle::ThousandBloom||style==BurstStyle::Crossette||
				style==BurstStyle::Fish||style==BurstStyle::FallingLeaves||
				style==BurstStyle::Palm||style==BurstStyle::Waterfall;
			if(spherical) {
				// Project a 3-D shell: front/back stars overlap the interior,
				// with perspective and brightness separating them from its rim.
				if(style!=BurstStyle::Peony&&style!=BurstStyle::Strobe&&style!=BurstStyle::Dahlia)
					shell*=std::sqrt(1.f-projectedDepth*projectedDepth);
				shell/=1.f-0.23f*projectedDepth;
				const float front=(projectedDepth+0.96f)/1.92f;
				facingBrightness=0.52f+0.58f*front;
				size*=0.72f+0.48f*front;
				if(style==BurstStyle::Peony||style==BurstStyle::Pistil||style==BurstStyle::Chrysanthemum||
					style==BurstStyle::Willow||style==BurstStyle::ColorChange||style==BurstStyle::AfterglowStrobe)
					trail*=0.82f+0.28f*front;
			}
			if(style==BurstStyle::Ring||style==BurstStyle::ColorWheel) {
				const float front=(std::sin(angle)+1.f)*.5f;
				facingBrightness=.62f+.48f*front;size*=.82f+.30f*front;
			}
			Vec2 velocity{std::cos(angle) * speed * shell, std::sin(angle) * speed * shell};
			if (style == BurstStyle::Ring) {
				const float a = fraction * 2.f * kPi;
				const float rx = std::cos(a) * speed * shell;
				const float ry = std::sin(a) * speed * shell * ringAspect;
				velocity = {rx * std::cos(rotation) - ry * std::sin(rotation),
					rx * std::sin(rotation) + ry * std::cos(rotation)};
			}
			if (style == BurstStyle::Heart) {
				const auto point=_heartContour(fraction);
				velocity = {point.x*speed,point.y*speed};
			}
			if(style==BurstStyle::PetalBloom) {
				// A bowl opening upward: the back rim sits above the front rim.
				// The petals expand around a projected ellipse, rather than
				// radiating evenly above and below the centre.
				const float front=(std::sin(angle)+1.f)*.5f;
				const float x=std::cos(angle),y=.82f*std::sin(angle)-.16f;
				const float rimX=x*std::cos(petalTilt)-y*std::sin(petalTilt);
				const float rimY=x*std::sin(petalTilt)+y*std::cos(petalTilt);
				const float side=std::copysign((std::max)(.32f,std::abs(rimX)),rimX);
				velocity={(rimX+.60f*side)*dynamics.motionRate*dynamics.motionStrength,
					(rimY-dynamics.petalLift)*dynamics.motionRate*dynamics.motionStrength};
				size*=.82f+.28f*front;facingBrightness=.68f+.38f*front;
			}
			_addParticle(pos, velocity, palette.color[colorIndex], life, size, dynamics, brightness*facingBrightness, trail,false,
				style==BurstStyle::AfterglowStrobe?1.8f:style==BurstStyle::PetalBloom?1.65f:1.15f);
		}

		if (style == BurstStyle::ThousandBloom) {
			const unsigned children = 12 + _next() % 7;
			for (unsigned i = 0; i < children; ++i) {
				Dynamics dynamics;
				dynamics.variant=variant;
				dynamics.depthScale = depth;
				dynamics.group = parent.group;
				dynamics.drag = 0.65f;
				dynamics.gravity = 28.f * depth;
				dynamics.child = ChildKind::Flower;
				const float z=2.f*std::fmod(i*.618034f+rotation/(2.f*kPi),1.f)-1.f;
				const float front=(z+1.f)*.5f;
				dynamics.depthScale=depth*(.90f+.18f*front);
				dynamics.childRadius = _range(25.f, 45.f) * depth*(.82f+.25f*front);
				dynamics.childCount = 24 + _next() % 13;
				dynamics.childColor = palette.color[i % palette.count];
				dynamics.childAccent = palette.color[(i + 1) % palette.count];
				const float angle = rotation + static_cast<float>(i) / children * 2.f * kPi;
				const float projection=std::sqrt((std::max)(.025f,1.f-z*z))/(1.f-.16f*z);
				const float v = radius * _range(0.85f, 1.3f)*projection;
				_addParticle(pos, {std::cos(angle) * v, std::sin(angle) * v},
					dynamics.childColor, _range(0.55f, 0.9f), 1.8f * depth*(.82f+.30f*front), dynamics, brightness, 1.1f);
			}
		}
		if (saturn) {
			Dynamics dynamics;
			dynamics.depthScale = depth;
			dynamics.group = parent.group;
			dynamics.gravity *= depth;
			for (unsigned i = 0; i < 32; ++i) {
				const float angle = _range(0.f, 2.f * kPi);
				const float v = speed * _range(0.12f, 0.3f);
				_addParticle(pos, {std::cos(angle) * v, std::sin(angle) * v},
					palette.color[(std::min)(1u, palette.count - 1)], _range(1.7f, 2.15f),
					_range(0.65f, 1.f) * depth, dynamics, brightness, 0.55f);
			}
		}
		// A small, brief hot center and sparse falling embers provide two scales.
		Dynamics normal;
		normal.depthScale = depth;
		normal.group = parent.group;
		normal.gravity *= depth;
		for (unsigned i = 0; i < 8; ++i)
			_addParticle(pos, {_range(-25.f, 25.f) * depth, _range(-25.f, 25.f) * depth},
				{1.f, 0.95f, 0.78f}, _range(0.15f, 0.32f), _range(1.f, 1.8f) * depth, normal, brightness, 0.6f);
		normal.drag = 0.8f;
		normal.gravity = 43.f * depth;
		for (unsigned i = 0; i < 10; ++i) {
			const float angle = _range(0.f, 2.f * kPi);
			const float v = speed * _range(0.3f, 0.7f);
			_addParticle(pos, {std::cos(angle) * v, std::sin(angle) * v},
				parent.showLayer ? palette.color[0] : RGB{1.f, _range(0.38f, 0.65f), 0.12f},
				_range(2.3f, 3.1f), _range(0.5f, 0.85f) * depth,
				normal, brightness, 1.2f);
		}

		const float scale = (std::min)(1.f,(baseRadius - 55.f) / 125.f);
		const float lightRadius = grand ? _range(1100.f, 1350.f) :
			(500.f + 280.f * scale) * depth * (style == BurstStyle::Heart ? 0.8f : 1.f);
		const float intensity = grand ? 1.f : (std::min)(1.f, (0.52f + 0.48f * scale) * brightness);
		RGB lightColor = palette.color[0];
		for (unsigned i = 1; i < palette.count; ++i) {
			const float weight = i == 1 ? 0.16f : 0.08f;
			lightColor.r += palette.color[i].r * weight;
			lightColor.g += palette.color[i].g * weight;
			lightColor.b += palette.color[i].b * weight;
		}
		const float peak = (std::max)(lightColor.r, (std::max)(lightColor.g, lightColor.b));
		lightColor.r /= peak; lightColor.g /= peak; lightColor.b /= peak;
		_addFlash(pos, lightColor, intensity, lightRadius, flashLifetime, parent.group);
		if(style==BurstStyle::ColorChange||style==BurstStyle::AfterglowStrobe)
			for(auto &f:_flashes)if(f.id==_nextFlashId) {
				f.lateBlink=style==BurstStyle::AfterglowStrobe;
				f.colorShift=style==BurstStyle::ColorChange;f.stageA=f.color;
					f.stageB=parent.showLayer ? RGB{.78f*f.color.r+.22f*f.color.b,.78f*f.color.g+.22f*f.color.r,.78f*f.color.b+.22f*f.color.g} : RGB{1.f,.20f,.045f};
				f.stageC={1.f,.98f,.92f};
			}
		if(style==BurstStyle::ColorWheel)for(auto &f:_flashes)if(f.id==_nextFlashId) {
			f.colorWheel=true;f.wheelHue=rotation/(2.f*kPi);f.stageA=f.color;
		}
		if(style==BurstStyle::LayeredBloom)for(auto &f:_flashes)if(f.id==_nextFlashId)f.doubleBloom=true;
		if(variant!=BurstVariant::Plain)for(auto&f:_flashes)if(f.id==_nextFlashId)_setFlashVariant(f,variant);
	}

	void _explodeChild(const PendingChild &child)
	{
		const Dynamics source = child.dynamics;
		if(source.child==ChildKind::Word||source.child==ChildKind::WordCompanion){_explode({child.pos,source,child.brightness});return;}
		const unsigned available = _flowerSpace();
		const bool cross = source.child == ChildKind::Cross;
		// A crossette remains a complete four-way split at the budget limit.
		if (available < 4 || (cross && available < source.childCount))
			return;
		const unsigned count = (std::min)(source.childCount, available);
		++_secondaryCount;
		if (_soundTime-_lastChildSound>0.09) {
			_sound(SoundKind::Child,child.pos,source.style,source.depthScale,0.28f);
			_lastChildSound=_soundTime;
		}
		Dynamics dynamics;
		dynamics.depthScale = source.depthScale;
		dynamics.group = source.group;
		dynamics.variant=source.variant;
		dynamics.gravity = 29.f * source.depthScale;
		dynamics.drag = source.child == ChildKind::Cross ? 0.9f : 1.2f;
		const float rotation = _range(0.f, 2.f * kPi);
		for (unsigned i = 0; i < count; ++i) {
			const float fraction = static_cast<float>(i) / count;
			const float angle = rotation + fraction * 2.f * kPi;
			const float speed = source.childRadius * (cross ? 1.7f : _range(1.05f, 1.5f));
			const RGB color = !cross && i % 4 == 0 ? source.childAccent : source.childColor;
			const float z=2.f*std::fmod(i*.618034f,1.f)-1.f;
			const float projection=cross?1.f:std::sqrt((std::max)(0.04f,1.f-z*z));
			float life=cross?_range(1.4f,1.85f):_range(1.15f,1.65f);
			_applyVariant(dynamics,color,life);
			_addParticle(child.pos, {std::cos(angle) * speed*projection + child.velocity.x * 0.16f,
				std::sin(angle) * speed*projection + child.velocity.y * 0.16f}, color,
				life,
				(cross ? 1.15f : _range(0.65f, 1.05f)) * source.depthScale,
				dynamics, child.brightness*(cross?1.f:.8f+.25f*z), cross ? 1.9f : 0.7f,false,1.30f);
		}
		_addFlash(child.pos, source.childColor, 0.24f * child.brightness,
			560.f * source.depthScale,source.variant==BurstVariant::Plain?1.05f:cross?1.85f:1.65f,source.group,true);
		if(source.variant!=BurstVariant::Plain)for(auto&f:_flashes)
			if(f.group==source.group&&f.secondary)_setFlashVariant(f,source.variant);
	}

	void _advance(float dt)
	{
		_soundTime+=dt/kPlaybackSpeed;
		_scheduleShow(dt);
		_nextLaunch -= dt;
		if (_emissionEnabled && !_waveActive && _wordIndex < 0 && !_isMessage(_forcedStyle) && _nextLaunch <= 0.f) {
			const bool launched = _launch();
			if (!launched) {
				_nextLaunch = 0.10f;
			} else if (_lastLaunched != BurstStyle::Yonshakudama) {
				_nextLaunch = _range(0.90f, 1.35f);
				if (_unit() < 0.25f)
					_doubleLaunch = _range(0.12f, 0.24f);
			}
		}
		if (_emissionEnabled && !_waveActive && _wordIndex < 0 && _doubleLaunch >= 0.f) {
			_doubleLaunch -= dt;
			if (_doubleLaunch <= 0.f) {
				_doubleLaunch = -1.f;
				_launch();
			}
		}
		const auto advanceFlashes = [dt](std::vector<Flash> &flashes) {
			for (auto &flash : flashes) {
				flash.age += dt;
				if(flash.colorShift)flash.color=_evolved(flash.stageA,flash.stageB,flash.stageC,flash.age*flash.colorTimeScale);
				if(flash.colorWheel)flash.color=_wheelColor(flash.wheelHue,flash.age,flash.stageA);
			}
			flashes.erase(std::remove_if(flashes.begin(), flashes.end(),
				[](const Flash &f) { return f.age >= f.lifetime; }), flashes.end());
		};
		advanceFlashes(_flashes);
		advanceFlashes(_retiredSkyFlashes);

		// Copy events before compacting. No pending event contains a particle
		// pointer/index, and no append occurs while particle references are live.
		Burst bursts[kMaxRockets];
		PendingChild children[64];
		PendingChild wordChildren[14];
		Trail trails[16];
		unsigned burstCount = 0, trailCount = 0, childCount = 0, wordChildCount = 0;
		for (std::size_t i = 0; i < _particles.size(); ++i) {
			auto &p = _particles[i];
			auto &dynamics = _dynamics[i];
			const float previousAge=p.age;
			p.age += dt;
			if(p.age<0.f)continue;
			if(previousAge<0.f&&dynamics.ascentFlame)_sound(SoundKind::Launch,p.pos,dynamics.style,1.f,.42f);
			if (p.age >= p.lifetime) {
				if (p.rocket && burstCount < kMaxRockets)
					bursts[burstCount++] = {p.pos, dynamics, p.depthBrightness};
				else if ((dynamics.child == ChildKind::Word||dynamics.child==ChildKind::WordCompanion) && wordChildCount < 14)
					wordChildren[wordChildCount++] = {p.pos, p.velocity, dynamics, p.depthBrightness};
				else if (dynamics.child != ChildKind::None && childCount < 64)
					children[childCount++] = {p.pos, p.velocity, dynamics, p.depthBrightness};
				continue;
			}
			float drag = dynamics.drag, gravity = dynamics.gravity;
			if (!p.rocket && ((_isMessage(dynamics.style)&&dynamics.glyph>=0) || dynamics.style == BurstStyle::Heart)) {
				const float release = (std::min)(1.f, (std::max)(0.f, (p.age-dynamics.motionPhase)/0.6f));
				const float blend = release*release*(3.f-2.f*release);
				drag += (0.65f-drag)*blend;
				gravity += (dynamics.motionRate-gravity)*blend;
				p.velocity.x += dynamics.motionStrength*blend*dt;
				p.trailScale = dynamics.style == BurstStyle::Heart ?
					0.18f + 0.47f*blend : 0.08f + 0.57f*blend;
			}
			const float decay = std::exp(-drag * dt);
			p.velocity.x *= decay;
			p.velocity.y = p.velocity.y * decay + gravity * (1.f - decay) / drag;
			if (dynamics.style == BurstStyle::Fish) {
				const float turn = std::sin(dynamics.motionPhase+p.age*dynamics.motionRate)*dynamics.motionStrength*dt;
				const float vx=p.velocity.x, vy=p.velocity.y;
				p.velocity.x=vx*std::cos(turn)-vy*std::sin(turn);
				p.velocity.y=vx*std::sin(turn)+vy*std::cos(turn);
			} else if (dynamics.style == BurstStyle::FallingLeaves)
				p.velocity.x+=std::sin(dynamics.motionPhase+p.age*dynamics.motionRate)*dynamics.motionStrength*dt;
			p.pos.x += p.velocity.x * dt;
			p.pos.y += p.velocity.y * dt;
			if(!p.rocket&&dynamics.style==BurstStyle::PetalBloom) {
				const float t=p.age,r=dynamics.motionStrength,a=dynamics.motionPhase,k=dynamics.motionRate;
				const float decay=std::exp(-k*t),expand=1.f-decay;
				const float x=std::cos(a),y=.82f*std::sin(a)-.16f;
				const float rimX=x*std::cos(dynamics.petalTilt)-y*std::sin(dynamics.petalTilt);
				const float rimY=x*std::sin(dynamics.petalTilt)+y*std::cos(dynamics.petalTilt);
				const float side=std::copysign((std::max)(.32f,std::abs(rimX)),rimX);
				// One continuous drag/gravity flight from ignition. Every
				// petal starts upward, crests once and falls: no second kick.
				p.pos={dynamics.petalOrigin.x+(rimX+.60f*side)*r*expand,
					dynamics.petalOrigin.y+r*((rimY-dynamics.petalLift)*expand+dynamics.petalGravity*(t-expand/k))};
				p.velocity={(rimX+.60f*side)*r*k*decay,
					r*((rimY-dynamics.petalLift)*k*decay+dynamics.petalGravity*(1.f-decay))};
			}
			if(dynamics.colorShift)p.color=_evolved(dynamics.stageA,dynamics.stageB,dynamics.stageC,p.age*dynamics.colorTimeScale,dynamics.colorOffset);
			if(dynamics.colorWheel) {
				p.color=_wheelColor(dynamics.wheelHue,p.age,dynamics.stageA);
				const float travel=(std::max)(0.f,p.age-.25f)*.50f;
				// Short flashes chase around the ring with the colours.
				const float phase=8.f*(travel-dynamics.wheelHue);
				const float beat=phase-std::floor(phase);
				const float pulse=std::clamp(beat/.06f,0.f,1.f)*std::clamp((.42f-beat)/.10f,0.f,1.f);
				const float reveal=std::clamp((p.age-.18f)/.4f,0.f,1.f);
				p.shimmer=1.f-reveal*(.90f-.90f*pulse);
			}
			if(dynamics.variant==BurstVariant::Reignite&&!p.rocket) {
				const float progress=p.age/p.lifetime;
				const float onset=p.lifetime*.55f+.12f*(dynamics.blinkPhase/(2.f*kPi)-.5f);
				if(p.age<onset)p.shimmer=std::clamp(1.f-(progress-.18f)/.24f,.03f,1.f);
				else {
					const float pulse=.5f+.5f*std::sin(dynamics.blinkPhase+(p.age-onset)*dynamics.blinkRate*2.f*kPi);
					float warmth=std::clamp((p.age-onset)/.22f,0.f,1.f);warmth=warmth*warmth*(3.f-2.f*warmth);
					p.shimmer=.03f+warmth*(.19f+.78f*pulse*pulse*pulse);
				}
			} else if(dynamics.style==BurstStyle::LayeredBloom&&!p.rocket) {
				float reveal=std::clamp((p.age-dynamics.revealAt)/.45f,0.f,1.f);reveal=reveal*reveal*(3.f-2.f*reveal);
				const float phase=dynamics.blinkPhase+p.age*dynamics.blinkRate*2.f*kPi;
				const float pulse=.5f+.5f*std::sin(phase+.48f*std::sin(phase*.61f+dynamics.blinkPhase));
				const bool branch=dynamics.trailEmission>0.f;
				p.shimmer=branch&&p.age<1.55f?1.f:reveal*(.22f+.78f*std::pow(pulse,3.f));
			} else if(dynamics.style==BurstStyle::AfterglowStrobe&&!p.rocket) {
				const float onset=1.4f+.18f*(dynamics.blinkPhase/(2.f*kPi)-.5f);
				if(p.age<onset)p.shimmer=std::clamp(1.f-(p.age-.35f)/.6f,.025f,1.f);
				else {
					const float pulse=.5f+.5f*std::sin(dynamics.blinkPhase+(p.age-onset)*dynamics.blinkRate*2.f*kPi);
					float warmth=std::clamp((p.age-onset)/.22f,0.f,1.f);warmth=warmth*warmth*(3.f-2.f*warmth);
					p.shimmer=.025f+warmth*(.195f+.78f*std::pow(pulse,3.f));
				}
			} else if (dynamics.blinkRate > 0.f && p.age > 0.15f) {
				const float pulse = 0.5f + 0.5f * std::sin(dynamics.blinkPhase +
					(p.age - 0.15f) * dynamics.blinkRate * 2.f * kPi);
				const float blend = (std::min)(1.f, (p.age - 0.15f) / 0.12f);
				p.shimmer = 1.f - blend + blend * (dynamics.twinkleFloor + (1.f-dynamics.twinkleFloor) * std::pow(pulse, 3.f));
			}
			// Trail emission is continuous and one-way; head flashes never
			// relight an entire historical streak.
			if(!p.rocket&&dynamics.blinkRate>0.f) {
				float settle=std::clamp((p.age/p.lifetime-.72f)/.28f,0.f,1.f);
				settle=settle*settle*(3.f-2.f*settle);
				p.shimmer+=(.18f-p.shimmer)*settle;
			}
			p.trailVisibility=dynamics.trailEmission;
			// Let the original gold trail cool continuously; otherwise its bright
			// endpoint fills the dark head sector and hides the travelling band.
			if(dynamics.colorWheel)
				p.trailVisibility*=.08f+.92f*std::exp(-2.8f*(std::max)(0.f,p.age-.20f));
			else if(dynamics.variant==BurstVariant::Reignite)
				p.trailVisibility*=std::exp(-2.2f*p.age*3.2f/p.lifetime);
			else if(dynamics.style==BurstStyle::AfterglowStrobe)
				p.trailVisibility*=std::exp(-2.2f*p.age);
			else if(dynamics.style==BurstStyle::LayeredBloom) {
				float reveal=std::clamp((p.age-dynamics.revealAt)/.45f,0.f,1.f);reveal=reveal*reveal*(3.f-2.f*reveal);
				p.trailVisibility*=reveal*std::exp(-.65f*p.age);
			}
			if (dynamics.curvedTrail) {
				dynamics.historyClock += dt;
				if (dynamics.historyClock >= 0.045f) {
					dynamics.historyClock -= 0.045f;
					const unsigned historyLimit=dynamics.style==BurstStyle::Fish?9u:dynamics.trailSamples;
					if (p.historyCount == historyLimit) {
						for (unsigned h = 1; h < p.historyCount; ++h)
						{
							p.history[h - 1] = p.history[h];
							p.historyColors[h-1]=p.historyColors[h];
							p.historyVisibility[h-1]=p.historyVisibility[h];
						}
						--p.historyCount;
					}
					p.history[p.historyCount] = p.pos;
					p.historyVisibility[p.historyCount] = p.trailVisibility;
					p.historyColors[p.historyCount++] = dynamics.colorWheel?dynamics.stageA:p.color;
				}
			}
			if ((p.rocket||dynamics.ascentFlame) && trailCount < 16 &&
				_unit() < (p.rocket?85.f:26.f) * dt)
				trails[trailCount++] = {p.pos, dynamics.depthScale, p.depthBrightness};
		}
		std::size_t alive = 0;
		for (std::size_t i = 0; i < _particles.size(); ++i) {
			const auto &p = _particles[i];
			if (p.age >= p.lifetime || p.pos.y > 1260.f ||
				p.pos.x < -250.f || p.pos.x > 3050.f || p.pos.y < -250.f)
				continue;
			if (alive != i) {
				_particles[alive] = p;
				_dynamics[alive] = _dynamics[i];
			}
			++alive;
		}
		_particles.resize(alive);
		_dynamics.resize(alive);
		for (unsigned i = 0; i < trailCount; ++i) {
			Dynamics dynamics;
			dynamics.gravity *= trails[i].depth;
			dynamics.depthScale = trails[i].depth;
			_addParticle(trails[i].pos, {_range(-12.f, 12.f) * trails[i].depth, _range(12.f, 30.f) * trails[i].depth},
				{1.f, _range(0.4f, 0.72f), 0.18f}, _range(0.18f, 0.43f),
				_range(0.6f, 1.1f) * trails[i].depth, dynamics, trails[i].brightness, 0.75f);
		}
		for (unsigned i = 0; i < burstCount; ++i)
			_explode(bursts[i]);
		// A dense secondary bloom must not consume the synchronized glyph queue.
		for (unsigned i = 0; i < wordChildCount; ++i)
			_explodeChild(wordChildren[i]);
		for (unsigned i = 0; i < childCount; ++i)
			_explodeChild(children[i]);
		_advanceLightSlots(dt);
	}

	void _advanceLightSlots(float dt)
	{
		// Durations are expressed in real seconds, converted once to the same
		// artistic clock as the particles. Rendering never advances these slots.
		constexpr float retireDuration = 0.13f * kPlaybackSpeed;
		constexpr float attackDuration = 0.075f * kPlaybackSpeed;
		auto source = [&](std::uint64_t id) -> const Flash * {
			for (const auto &flash : _flashes)
				if (flash.id == id)
					return &flash;
			return nullptr;
		};
		auto assigned = [&](std::uint64_t id) {
			for (const auto &slot : _lightSlots)
				if (slot.id == id)
					return true;
			return false;
		};
		for (auto &slot : _lightSlots) {
			if (!slot.id)
				continue;
			const auto *target = source(slot.id);
			if (!target && !slot.retiring) {
				slot.retiring = true;
				slot.retirementAge = 0.f;
				slot.retirementPower = slot.output.intensity;
			}
			if (slot.retiring) {
				// Preserve the old source's exact position, radius and RGB.
				// Moving a dying green lamp toward a new pink one would create
				// an unrelated travelling light and false intermediate colours.
				slot.retirementAge += dt;
				slot.output.intensity = slot.retirementPower *
					(std::max)(0.f, 1.f - slot.retirementAge / retireDuration);
				if (slot.retirementAge >= retireDuration || slot.output.intensity <= 0.002f) {
					slot.id = 0;
					slot.output.intensity = 0.f;
					slot.retiring = false;
					slot.recycled = slot.retirementPower > 0.02f;
				}
				continue;
			}
			slot.attackAge += dt;
			const float attack = (std::min)(1.f, slot.attackAge / attackDuration);
			const float fadeIn = slot.recycled ? attack * attack * (3.f - 2.f * attack) : 1.f;
			slot.output = {target->pos, target->color, _flashIntensity(*target) * fadeIn,
				target->radius, 1.f, false, target->id};
		}

		// At most four logical targets exist. Unassigned targets wait for an
		// old source to fade; they never overwrite a still-bright output slot.
		for (auto &slot : _lightSlots) {
			if (slot.id)
				continue;
			const Flash *target = nullptr;
			float strongest = -1.f;
			for (const auto &flash : _flashes) {
				if (assigned(flash.id))
					continue;
				const float intensity = _flashIntensity(flash);
				if (intensity > strongest) {
					strongest = intensity;
					target = &flash;
				}
			}
			if (!target) {
				slot.recycled = false;
				continue;
			}
			slot.id = target->id;
			slot.retirementAge = slot.retirementPower = 0.f;
			slot.attackAge = slot.recycled ? 0.f : attackDuration;
			// A genuinely unused slot keeps the burst's 30% opening energy.
			// Reused slots switch identity only at zero, then fade in in place.
			slot.output = {target->pos, target->color, slot.recycled ? 0.f : strongest,
				target->radius, 1.f, false, target->id};
		}
	}

	void _refreshLights()
	{
		_skyGlows.clear();
		for (const auto &flash : _flashes)
			_skyGlows.push_back({flash.pos, flash.color, _flashIntensity(flash),
				flash.radius, 0.f, false, flash.id,coolingScale(flash.age,flash.lifetime),_flashIgnition(flash)});
		for (const auto &flash : _retiredSkyFlashes)
			_skyGlows.push_back({flash.pos, flash.color, _flashIntensity(flash),
				flash.radius, 0.f, false, flash.id,coolingScale(flash.age,flash.lifetime),_flashIgnition(flash)});
		_lights.clear();
		for (const auto &slot : _lightSlots)
			if (slot.id)
				_lights.push_back(slot.output);
		// A rising shell emits a small local glow. It is deliberately too
		// weak to trigger the exposure/silhouette response of an explosion.
		for (std::size_t i = 0; i < _particles.size(); ++i) {
			if (_lights.size() >= kMaxLights)
				break;
			const auto &particle = _particles[i];
			if (!particle.rocket)
				continue;
			const float ignition = (std::min)(1.f, particle.age / 0.25f);
			_lights.push_back({particle.pos, particle.color,
				0.09f * ignition * (std::min)(1.f, particle.depthBrightness),
				210.f * _dynamics[i].depthScale, 0.f, true});
		}
	}
};

} // namespace RooftopFX

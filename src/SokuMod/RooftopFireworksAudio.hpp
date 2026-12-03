#pragma once
#include "RooftopFireworksSimulation.hpp"
#include <memory>

namespace RooftopFX {
// Shared by the Windows output device and offline audiovisual verification.
class SoundMixer {
public:
	static constexpr unsigned Rate=44100, MaxVoices=40;
	struct Acoustics { float distance,delay,gain,pan,cutoff,echo,width; };
	SoundMixer();
	~SoundMixer();
	SoundMixer(const SoundMixer&)=delete;
	SoundMixer& operator=(const SoundMixer&)=delete;
	static Acoustics spatial(const SoundEvent&,Vec2 listener);
	void submit(const SoundEvent&,Vec2 listener,float volume=0.65f,float elapsed=0.f);
	void setListener(Vec2 listener);
	void render(std::int16_t *stereo,unsigned frames);
	void fadeOut();
	void clear();
	unsigned voices() const;
	unsigned lastDirectSample() const;
private:
	struct Impl;
	std::unique_ptr<Impl> _impl;
};

// Only this collector touches the visual simulation. It discards history on
// late joins, room/clock changes and stale frames, retaining only ongoing ascent;
// it never mutates visual RNG.
class SoundCollector {
public:
	std::vector<SoundEvent> collect(const Simulation&,bool active);
	void reset() { _ready=false; }
private:
	bool _ready=false;
	std::uint32_t _seed=0;
	std::uint64_t _last=0;
	double _time=0;
};

class Audio {
public:
	Audio();
	~Audio();
	Audio(const Audio&)=delete;
	Audio& operator=(const Audio&)=delete;
	void update(const Simulation&,Vec2 listener,bool active,float volume);
	void stop();
private:
	struct Impl;
	std::unique_ptr<Impl> _impl;
};
}

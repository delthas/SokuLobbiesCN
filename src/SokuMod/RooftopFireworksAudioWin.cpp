#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <mmsystem.h>
#include "RooftopFireworksAudio.hpp"
#include <atomic>
#include <mutex>
#include <condition_variable>
#include <thread>
#include <chrono>

namespace RooftopFX {
namespace {
struct OutputDevice {
	static constexpr unsigned Frames=SoundMixer::Rate*12/1000,Buffers=4;
	HWAVEOUT handle=nullptr;
	HANDLE completed=nullptr;
	std::array<WAVEHDR,Buffers> headers{};
	std::array<std::array<std::int16_t,Frames*2>,Buffers> pcm{};
	unsigned prepared=0;
	bool open() {
		completed=CreateEventW(nullptr,FALSE,FALSE,nullptr);
		if(!completed)return false;
		WAVEFORMATEX f{};f.wFormatTag=WAVE_FORMAT_PCM;f.nChannels=2;
		f.nSamplesPerSec=SoundMixer::Rate;f.wBitsPerSample=16;
		f.nBlockAlign=4;f.nAvgBytesPerSec=f.nSamplesPerSec*4;
		if(waveOutOpen(&handle,WAVE_MAPPER,&f,reinterpret_cast<DWORD_PTR>(completed),0,CALLBACK_EVENT)!=MMSYSERR_NOERROR)return false;
		for(unsigned i=0;i<Buffers;++i) {
			headers[i].lpData=reinterpret_cast<LPSTR>(pcm[i].data());
			headers[i].dwBufferLength=sizeof(pcm[i]);
			if(waveOutPrepareHeader(handle,&headers[i],sizeof(WAVEHDR))!=MMSYSERR_NOERROR)return false;
			++prepared;
		}
		return true;
	}
	~OutputDevice() {
		if(handle) {
			waveOutReset(handle);
			for(unsigned i=0;i<prepared;++i)waveOutUnprepareHeader(handle,&headers[i],sizeof(WAVEHDR));
			waveOutClose(handle);
		}
		if(completed)CloseHandle(completed);
	}
};
}
struct Audio::Impl {
	SoundCollector collector;
	std::thread worker;
	std::atomic_bool stopping{false};
	std::atomic_bool workerFinished{false},deviceReady{false};
	std::chrono::steady_clock::time_point nextAttempt{};
	std::mutex mutex;
	std::condition_variable wake;
	struct Pending {
		SoundEvent event;
		float age;
		std::chrono::steady_clock::time_point queued;
	};
	std::vector<Pending> pending;
	Vec2 listener{2100.f,1060.f};
	float volume=0.f;
	bool active=false,reset=false;
	std::uint32_t seed=0;
	double time=0;
	void run() noexcept {
		// A completed std::thread remains joinable. Publish completion on every
		// exit path so the game thread can reap it and retry a lost device.
		struct Completion {
			Impl &owner;
			~Completion() {
				owner.deviceReady.store(false,std::memory_order_release);
				owner.workerFinished.store(true,std::memory_order_release);
			}
		} completion{*this};
		try {
			SoundMixer mixer;
			OutputDevice output;
			if(!output.open()) {OutputDebugStringA("Rooftop audio: no output device; visuals continue.\n");return;}
			deviceReady.store(true,std::memory_order_release);
			unsigned next=0;
			bool draining=false;
			float outputGain=0.f;
			while(!stopping.load(std::memory_order_relaxed)) {
				std::vector<Pending> events;
				Vec2 position;float gain;bool playing,clear;
				{
					std::unique_lock<std::mutex> lock(mutex);
					wake.wait(lock,[this,&draining]{return stopping.load(std::memory_order_relaxed)||active||reset||draining;});
					if(stopping.load(std::memory_order_relaxed))break;
					events.swap(pending);position=listener;gain=volume;playing=active;
					clear=reset;reset=false;
				}
				if(clear) {
					mixer.fadeOut();
					draining=!playing;
				}
				if(playing)draining=false;
				if(!playing&&!draining)continue;
				mixer.setListener(position);
				unsigned buffered=0;
				for(const auto &header:output.headers)buffered+=(header.dwFlags&WHDR_INQUEUE)!=0;
				const auto now=std::chrono::steady_clock::now();
				if(playing)for(const auto &entry:events) {
					const float elapsed=entry.age+
						std::chrono::duration<float>(now-entry.queued).count()+
						buffered*OutputDevice::Frames/static_cast<float>(SoundMixer::Rate);
					mixer.submit(entry.event,position,0.65f,elapsed);
				}
				for(unsigned count=0;count<OutputDevice::Buffers;++count) {
					auto &header=output.headers[next];
					if(header.dwFlags&WHDR_INQUEUE)break;
					auto &pcm=output.pcm[next];
					mixer.render(pcm.data(),OutputDevice::Frames);
					// Apply the live SE gain to the whole mix, including existing tails.
					// Ramp over one audio block to avoid a click when the volume changes.
					const float targetGain=playing?gain:0.f;
					for(unsigned frame=0;frame<OutputDevice::Frames;++frame) {
						const float t=static_cast<float>(frame+1)/OutputDevice::Frames;
						const float frameGain=outputGain+(targetGain-outputGain)*t;
						for(unsigned channel=0;channel<2;++channel)
							pcm[frame*2+channel]=static_cast<std::int16_t>(pcm[frame*2+channel]*frameGain);
					}
					outputGain=targetGain;
					if(draining) {
						// Taper any residual reverb in the final block as well.
						constexpr unsigned fade=SoundMixer::Rate/250;
						for(unsigned i=0;i<fade;++i) {
							const unsigned frame=OutputDevice::Frames-fade+i;
							for(unsigned channel=0;channel<2;++channel) {
								auto &sample=output.pcm[next][frame*2+channel];
								sample=static_cast<std::int16_t>(sample*static_cast<int>(fade-i-1)/static_cast<int>(fade));
							}
						}
					}
					if(waveOutWrite(output.handle,&header,sizeof(header))!=MMSYSERR_NOERROR)return;
					next=(next+1)%OutputDevice::Buffers;
					if(draining) {
						mixer.clear();
						draining=false;
						break;
					}
				}
				if(playing||draining) {
					// Wake when a block is returned, independent of Windows' Sleep timer granularity.
					if(WaitForSingleObject(output.completed,25)==WAIT_FAILED)return;
				}
			}
		} catch(...) {
			OutputDebugStringA("Rooftop audio stopped after an output error; visuals continue.\n");
		}
	}
	void finish() {
		{
			std::lock_guard<std::mutex> lock(mutex);
			stopping.store(true,std::memory_order_relaxed);
		}
		wake.notify_one();
		if(worker.joinable())worker.join();
	}
};
Audio::Audio():_impl(new Impl) {}
Audio::~Audio(){_impl->finish();}
void Audio::stop() {
	_impl->collector.reset();
	{
		std::lock_guard<std::mutex> lock(_impl->mutex);
		if(_impl->active) {_impl->active=false;_impl->pending.clear();_impl->reset=true;}
	}
	_impl->wake.notify_one();
}
void Audio::update(const Simulation &s,Vec2 listener,bool active,float volume) {
	if(!active){stop();return;}
	const auto now=std::chrono::steady_clock::now();
	if(_impl->worker.joinable()&&_impl->workerFinished.load(std::memory_order_acquire)) {
		_impl->worker.join();
		stop();
		_impl->nextAttempt=now+std::chrono::seconds(1);
	}
	if(!_impl->worker.joinable()) {
		// Unavailable or removed devices must not cause an every-frame reopen
		// loop, and disabling sound must never start another worker.
		if(now<_impl->nextAttempt)return;
		_impl->collector.reset();
		_impl->workerFinished.store(false,std::memory_order_relaxed);
		_impl->deviceReady.store(false,std::memory_order_relaxed);
		try {_impl->worker=std::thread([this]{_impl->run();});}
		catch(...) {stop();_impl->nextAttempt=now+std::chrono::seconds(1);}
		return;
	}
	if(!_impl->deviceReady.load(std::memory_order_acquire)) {
		_impl->collector.reset();
		return;
	}
	if(_impl->seed!=s.soundSeed()||s.soundTime()<_impl->time||s.soundTime()-_impl->time>0.5)stop();
	_impl->seed=s.soundSeed();_impl->time=s.soundTime();
	auto events=_impl->collector.collect(s,true);
	{
		std::lock_guard<std::mutex> lock(_impl->mutex);
		_impl->listener=listener;_impl->volume=volume;_impl->active=true;
		for(const auto &e:events)if(_impl->pending.size()<96)
			_impl->pending.push_back({e,static_cast<float>(std::max(0.0,s.soundTime()-e.time)),now});
	}
	_impl->wake.notify_one();
}
}

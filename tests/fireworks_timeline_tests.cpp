#ifdef NDEBUG
#undef NDEBUG
#endif
#include "RooftopFireworksTimeline.hpp"
#include <chrono>
#include <cmath>
#include <iostream>
#include <stdexcept>
#include <thread>

using RooftopFX::SharedTimeline;
using RooftopFX::Simulation;

static void require(bool value, const char *message)
{
	if (!value)
		throw std::runtime_error(message);
}

static bool same(const Simulation &a, const Simulation &b)
{
	if (a.particles().size() != b.particles().size() ||
		a.lights().size() != b.lights().size() ||
		a.lastBurstStyle() != b.lastBurstStyle() ||
		a.burstCount() != b.burstCount() ||
		a.secondaryBurstCount() != b.secondaryBurstCount() ||
		a.pendingChildren() != b.pendingChildren())
		return false;
	for (std::size_t i = 0; i < a.particles().size(); ++i) {
		const auto &x = a.particles()[i], &y = b.particles()[i];
		if (x.pos.x != y.pos.x || x.pos.y != y.pos.y ||
			x.previous.x != y.previous.x || x.previous.y != y.previous.y ||
			x.velocity.x != y.velocity.x || x.velocity.y != y.velocity.y ||
			x.color.r != y.color.r || x.color.g != y.color.g || x.color.b != y.color.b ||
			x.age != y.age || x.lifetime != y.lifetime || x.size != y.size ||
			x.rocket != y.rocket || x.shimmer != y.shimmer ||
			x.trailScale != y.trailScale || x.depthBrightness != y.depthBrightness ||
			x.historyCount != y.historyCount || x.burning!=y.burning || x.coolingHold!=y.coolingHold)
			return false;
		for (unsigned h = 0; h < x.historyCount; ++h)
			if (x.history[h].x != y.history[h].x || x.history[h].y != y.history[h].y)
				return false;
	}
	for (std::size_t i = 0; i < a.lights().size(); ++i) {
		const auto &x = a.lights()[i], &y = b.lights()[i];
		if (x.pos.x != y.pos.x || x.pos.y != y.pos.y ||
			x.color.r != y.color.r || x.color.g != y.color.g || x.color.b != y.color.b ||
			x.intensity != y.intensity || x.radius != y.radius ||
			x.backlight != y.backlight || x.rocket != y.rocket)
			return false;
	}
	if(a.skyGlows().size()!=b.skyGlows().size())return false;
	for(std::size_t i=0;i<a.skyGlows().size();++i) {
		const auto&x=a.skyGlows()[i];const auto&y=b.skyGlows()[i];
		if(x.sourceId!=y.sourceId||x.pos.x!=y.pos.x||x.pos.y!=y.pos.y||
			x.color.r!=y.color.r||x.color.g!=y.color.g||x.color.b!=y.color.b||
			x.intensity!=y.intensity||x.radius!=y.radius||x.visualScale!=y.visualScale||x.ignition!=y.ignition)return false;
	}
	return true;
}

static Simulation reference(const std::string &room, std::int64_t ms)
{
	Simulation simulation(SharedTimeline::seedFor(room, SharedTimeline::segmentFor(ms)));
	simulation.resetForSharedSegment(SharedTimeline::seedFor(room,SharedTimeline::segmentFor(ms)),
		SharedTimeline::segmentFor(ms)*SharedTimeline::kSegmentMilliseconds);
	for (int tick = 0; tick < SharedTimeline::tickFor(ms); ++tick) {
		simulation.setWordEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-50)*60 && simulation.wordShowsStarted()<(simulation.newYearSegment()?2u:1u));
		simulation.setYearEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-200)*60);
		simulation.setThemeEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-35)*60);
        simulation.setWaveEmissionEnabled(tick < (SharedTimeline::kSegmentSeconds-120)*60);
		simulation.setGrandEmissionEnabled(tick < SharedTimeline::kGrandEmissionTicks);
		simulation.setEmissionEnabled(tick < SharedTimeline::kEmissionTicks);
		simulation.step(1.f / 60.f);
	}
	return simulation;
}

static void settle(SharedTimeline &timeline, Simulation &display, std::int64_t ms)
{
	const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(20);
	while (!timeline.update(display, ms)) {
		require(!timeline.ready(), "Inconsistent ready flag");
		require(timeline.lastSynchronousTicks() <= SharedTimeline::kMaxSynchronousTicks,
			"Main thread exceeded fixed-step budget");
		require(std::chrono::steady_clock::now() < deadline, "Async timeline did not finish");
		std::this_thread::sleep_for(std::chrono::milliseconds(1));
	}
	require(timeline.ready(), "Ready result must publish ready()");
	require(timeline.currentTick() == SharedTimeline::tickFor(ms), "Published wrong tick");
}

int main()
{
	try {
		const std::string room = "Shared Rooftop#2";
		// Beijing midnight is a shared segment boundary: immediate four-shell
		// launch, correct new digits, deterministic late join and no daily replay.
		constexpr std::int64_t newYear=1798732800000LL;
		SharedTimeline rollover;Simulation midnight;
		rollover.setRoom(room);
		for(int before:{50000,20000,1000}){
			settle(rollover,midnight,newYear-before);
			require(midnight.activeWordStyle()!=RooftopFX::BurstStyle::LoveMessage,"SOKU overlaps the midnight clearing window");
		}
		settle(rollover,midnight,newYear-17);
		require(midnight.calendarYear()==2026,"Year changed before midnight");
		settle(rollover,midnight,newYear);
		require(midnight.calendarYear()==2027&&midnight.wordShowActive()&&midnight.particles().size()==12,
			"Midnight must immediately launch four new-year carriers");
		for(const auto&p:midnight.particles())require(p.burning&&p.age<=0.f,"Midnight carriers must start together");
		require(same(midnight,reference(room,newYear)),"Midnight reference differs");
		for(int elapsed:{500,2000,3000,10000,30000}) {
			settle(rollover,midnight,newYear+elapsed);
			require(same(midnight,reference(room,newYear+elapsed)),"Rollover replay/late join differs");
			if(elapsed==2000)require(midnight.burstCount()==12,"Midnight volley delayed by companions");
		}
		settle(rollover,midnight,newYear+SharedTimeline::kSegmentMilliseconds);
		require(!midnight.wordShowActive(),"New Year repeated in next segment");
		settle(rollover,midnight,newYear+86400000LL);
		require(!midnight.wordShowActive(),"New Year repeats daily");
		constexpr std::int64_t base = 1710000000000LL / SharedTimeline::kSegmentMilliseconds * SharedTimeline::kSegmentMilliseconds; // UTC segment boundary.
		require(SharedTimeline::segmentFor(-1) == -1 &&
			SharedTimeline::tickFor(-1) == SharedTimeline::kSegmentTicks-1, "Negative UTC floor division failed");
		require(SharedTimeline::tickFor(base) == 0, "Fixture must begin on segment boundary");
		require(SharedTimeline::seedFor(room, 1) == SharedTimeline::seedFor(room, 1),
			"Room seed is unstable");
		require(SharedTimeline::seedFor(room, 1) != SharedTimeline::seedFor(room, 2) &&
			SharedTimeline::seedFor(room, 1) != SharedTimeline::seedFor(room + "other", 1),
			"Different rooms/segments need different deterministic seeds");

		SharedTimeline sixty, thirty, fast;
		Simulation a, b, c;
		require(!sixty.update(a, base) && !sixty.ready(), "Unset room should remain hidden");
		sixty.setRoom(room);
		thirty.setRoom(room);
		fast.setRoom(room);
		settle(sixty, a, base);
		settle(thirty, b, base);
		settle(fast, c, base);
		for (int tick = 1; tick <= 720; ++tick) {
			const auto ms = base + (tick * 1000 + 59) / 60;
			require(sixty.update(a, ms), "Normal 60 Hz update unexpectedly rebuilt");
			require(sixty.lastSynchronousTicks() <= 1, "Normal frame advanced too far");
		}
		for (int tick = 2; tick <= 720; tick += 2)
			require(thirty.update(b, base + (tick * 1000 + 59) / 60),
				"Normal 30 Hz update unexpectedly rebuilt");
		for (int elapsed = 7; elapsed < 12000; elapsed += 7)
			require(fast.update(c, base + elapsed), "High-frequency update unexpectedly rebuilt");
		require(fast.update(c, base + 12000), "High-frequency final tick unavailable");
		require(same(a, b) && same(a, c), "Different frame rates diverged");
		require(sixty.backgroundBuildCount() == 1 && thirty.backgroundBuildCount() == 1 &&
			fast.backgroundBuildCount() == 1, "Normal playback replayed from tick zero");

		SharedTimeline late;
		Simulation joined;
		late.setRoom(room);
		require(!late.update(joined, base + 12000), "Late join must rebuild off the main thread");
		settle(late, joined, base + 12000);
		require(same(a, joined) && same(a, reference(room, base + 12000)),
			"Late join did not match existing viewers exactly");

		const auto beforeGap = sixty.backgroundBuildCount();
		const auto updateStart = std::chrono::steady_clock::now();
		require(!sixty.update(a, base + 95000), "Large gap must be asynchronous");
		const auto updateMs = std::chrono::duration<double, std::milli>(
			std::chrono::steady_clock::now() - updateStart).count();
		require(sixty.lastSynchronousTicks() == 0, "Large gap ran synchronous catch-up");
		// Update the desired phase while its worker is still running.
		settle(sixty, a, base + 97000);
		require(sixty.backgroundBuildCount() <= beforeGap + 2, "Forward gap repeatedly reset history");
		require(same(a, reference(room, base + 97000)), "Long-gap forward seek diverged");

		require(!sixty.update(a, base + 10000), "Backwards clock must rebuild");
		settle(sixty, a, base + 10000);
		require(same(a, reference(room, base + 10000)), "Backwards clock rebuild diverged");
		const auto beforeSameRoom = sixty.backgroundBuildCount();
		sixty.setRoom(room);
		require(sixty.update(a, base + 10000) &&
			sixty.backgroundBuildCount() == beforeSameRoom, "Unchanged room reset playback");
		sixty.setRoom(room + "/other");
		require(!sixty.ready(), "Room change must hide previous room's show immediately");
		settle(sixty, a, base + 10000);
		require(same(a, reference(room + "/other", base + 10000)), "Room change retained old seed");

		// At the end of a segment, all flights/child blooms have naturally
		// completed. Grand shells stop at 108 s; ordinary shells at 112 s.
		// Check a late join inside that asymmetric window before draining.
		require(SharedTimeline::kGrandQuietSeconds == 12 && SharedTimeline::kQuietSeconds == 8,
			"Grand and ordinary drain windows changed");
		sixty.setRoom(room);
		settle(sixty, a, base + SharedTimeline::kSegmentMilliseconds - 10000);
		require(same(a, reference(room, base + SharedTimeline::kSegmentMilliseconds - 10000)),
			"Late join in grand-only quiet window diverged");
		settle(sixty, a, base + SharedTimeline::kSegmentMilliseconds - 1);
		require(same(a, reference(room, base + SharedTimeline::kSegmentMilliseconds - 1)),
			"Independent grand/ordinary emission windows diverged");
		require(a.particles().empty() && a.lights().empty() && a.pendingChildren() == 0,
			"Grand 12 s / ordinary 8 s quiet windows chopped an unfinished firework");
		require(!sixty.update(a, base + SharedTimeline::kSegmentMilliseconds), "New UTC segment must publish its own seed");
		settle(sixty, a, base + SharedTimeline::kSegmentMilliseconds);
		require(same(a, reference(room, base + SharedTimeline::kSegmentMilliseconds)), "UTC segment rollover diverged");

		const auto cancelStart = std::chrono::steady_clock::now();
		{
			SharedTimeline cancelled;
			Simulation discarded;
			cancelled.setRoom(room);
			cancelled.update(discarded, base + 107000);
		}
		const auto cancelMs = std::chrono::duration<double, std::milli>(
			std::chrono::steady_clock::now() - cancelStart).count();
		require(cancelMs < 250., "Cancellation waited for an entire history replay");
		std::cout << "PASS: deterministic room/UTC seeds; exact 30/60/143 FPS and late-join equality; "
			"bounded main-thread steps; forward/backward/room seeks; natural segment drain; "
			"safe worker cancellation.\n"
			<< "Long-gap update: " << updateMs << " ms; cancel/destruct: " << cancelMs << " ms\n";
		return 0;
	} catch (const std::exception &error) {
		std::cerr << "FAIL: " << error.what() << '\n';
		return 1;
	}
}

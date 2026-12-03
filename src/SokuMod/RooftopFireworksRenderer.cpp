#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "RooftopFireworksRenderer.hpp"
#include "RooftopFireworksSimulation.hpp"
#include <d3d9.h>
#include "shaders/RooftopFireworksBytecode.hpp"
#include <algorithm>
#include <array>
#include <cmath>
#include <vector>

namespace RooftopFX {
	namespace {
		constexpr float RoofEnd = 1220.f;
		constexpr unsigned MaxLights = 4;
		constexpr unsigned MaxParticles = 1800;
		constexpr unsigned MaxTrailSegments = 16;
		constexpr DWORD VertexFormat = D3DFVF_XYZRHW | D3DFVF_DIFFUSE | D3DFVF_TEX1;

		template<typename T> void release(T *&object)
		{
			if (object)
				object->Release();
			object = nullptr;
		}

		// DrawPrimitiveUP modifies stream 0, and Sprite::draw modifies the
		// texture/FVF. D3DSBT_ALL also saves these, not just the blend state.
		class ScopedState {
		public:
			explicit ScopedState(IDirect3DDevice9 *device)
			{
				if (device && SUCCEEDED(device->CreateStateBlock(D3DSBT_ALL, &_state))) {
					if (FAILED(_state->Capture()))
						release(_state);
				}
			}
			~ScopedState()
			{
				if (_state)
					_state->Apply();
				release(_state);
			}
			bool valid() const { return _state != nullptr; }
			ScopedState(const ScopedState &) = delete;
			ScopedState &operator=(const ScopedState &) = delete;
		private:
			IDirect3DStateBlock9 *_state = nullptr;
		};

		struct Vertex {
			float x, y, z, rhw;
			DWORD color;
			float u, v;
		};

		struct ScreenMap {
			// Match SokuLib::Sprite's XYZRHW convention exactly. Resolution
			// mods may transform DrawPrimitiveUP themselves; multiplying by
			// the viewport here would apply that scaling a second time.
			explicit ScreenMap(IDirect3DDevice9 *) {}
			Vertex vertex(float sx, float sy, DWORD color, float u, float v) const
			{
				return {sx - 0.5f, sy - 0.5f, 0.f, 1.f, color, u, v};
			}
		};

		float clamp01(float value)
		{
			return (std::max)(0.f, (std::min)(1.f, value));
		}

		DWORD color(const RGB &rgb, float alpha)
		{
			return D3DCOLOR_ARGB(static_cast<unsigned>(clamp01(alpha) * 255.f + 0.5f),
				static_cast<unsigned>(clamp01(rgb.r) * 255.f + 0.5f),
				static_cast<unsigned>(clamp01(rgb.g) * 255.f + 0.5f),
				static_cast<unsigned>(clamp01(rgb.b) * 255.f + 0.5f));
		}

		void appendQuad(std::vector<Vertex> &vertices, const ScreenMap &map,
			float cx, float cy, float ax, float ay, float bx, float by, DWORD tint, unsigned mode = 0)
		{
			const float u = static_cast<float>(mode * 2);
			const Vertex corners[] = {
				map.vertex(cx - ax - bx, cy - ay - by, tint, u, 0),
				map.vertex(cx + ax - bx, cy + ay - by, tint, u + 1, 0),
				map.vertex(cx + ax + bx, cy + ay + by, tint, u + 1, 1),
				map.vertex(cx - ax + bx, cy - ay + by, tint, u, 1)
			};
			vertices.insert(vertices.end(), {corners[0], corners[1], corners[2],
				corners[0], corners[2], corners[3]});
		}

		void appendCurvedTrail(std::vector<Vertex> &vertices, const ScreenMap &map,
			const Particle &particle, float translateX, float translateY, float zoom,
			float width, float brightness, unsigned historyCount)
		{
			// Each piece of the trail keeps its visibility from emission time.
			// A blinking head must not switch an already-burning trail on/off,
			// or reveal history recorded before a delayed star first ignited.
			unsigned limit = MaxTrailSegments;
			const bool distant = particle.depthBrightness < 0.75f;
			if (distant || zoom < 0.5f)
				limit = distant && zoom < 0.5f ? 6u : 8u;
			// Keep enough raster coverage for dying subpixel trails; reduce
			// energy in proportion to their physical width as they cool.
			const float coveredWidth=(std::max)(.75f,width);
			brightness*=width/coveredWidth;
			width=coveredWidth;
			const unsigned segments = (std::min)(limit, historyCount);
			const float retained=particleCoolingScale(particle);
			const float firstSample=historyCount*(1.f-retained);
			std::array<Vec2, MaxTrailSegments + 1> points{}, normals{};
			std::array<DWORD, MaxTrailSegments+1> tints{};
			for (unsigned i = 0; i <= segments; ++i) {
				const float index = firstSample+static_cast<float>(i)*historyCount*retained/segments;
				const unsigned low = static_cast<unsigned>(index);
				Vec2 position = particle.pos;
				RGB shade=particle.color;
				float visibility = particle.trailVisibility;
				if (low < historyCount) {
					const Vec2 &a = particle.history[low];
					const Vec2 &b = low + 1 < historyCount ? particle.history[low + 1] : particle.pos;
					const float fraction = index - low;
					position = {a.x + (b.x - a.x) * fraction, a.y + (b.y - a.y) * fraction};
					const RGB &ca=particle.historyColors[low];
					const RGB &cb=low+1<historyCount?particle.historyColors[low+1]:particle.color;
					shade={ca.r+(cb.r-ca.r)*fraction,ca.g+(cb.g-ca.g)*fraction,ca.b+(cb.b-ca.b)*fraction};
					const float va = particle.historyVisibility[low];
					const float vb = low + 1 < historyCount
						? particle.historyVisibility[low + 1] : particle.trailVisibility;
					visibility = va + (vb - va) * fraction;
				}
				points[i] = {position.x * zoom + translateX, position.y * zoom + translateY};
				tints[i]=color(shade, brightness * clamp01(visibility));
			}
			for (unsigned i = 0; i <= segments; ++i) {
				const Vec2 &a = points[i ? i - 1 : 0];
				const Vec2 &b = points[(std::min)(i + 1, segments)];
				const float dx = b.x - a.x, dy = b.y - a.y;
				const float length = std::sqrt(dx * dx + dy * dy);
				// SkyShader applies the taper once, using the global trail V.
				normals[i] = length > 0.001f ? Vec2{-dy / length * width, dx / length * width}
					: (i ? normals[i - 1] : Vec2{width, 0.f});
			}
			for (unsigned i = 0; i < segments; ++i) {
				const float v0 = static_cast<float>(i) / segments;
				const float v1 = static_cast<float>(i + 1) / segments;
				const auto &a = points[i], &b = points[i + 1], &na = normals[i], &nb = normals[i + 1];
				const Vertex corners[] = {
					map.vertex(a.x - na.x, a.y - na.y, tints[i], 2, v0),
					map.vertex(a.x + na.x, a.y + na.y, tints[i], 3, v0),
					map.vertex(b.x + nb.x, b.y + nb.y, tints[i+1], 3, v1),
					map.vertex(b.x - nb.x, b.y - nb.y, tints[i+1], 2, v1)
				};
				vertices.insert(vertices.end(), {corners[0], corners[1], corners[2],
					corners[0], corners[2], corners[3]});
			}
		}

		void setDrawingState(IDirect3DDevice9 *device, bool additive)
		{
			device->SetVertexShader(nullptr);
			device->SetFVF(VertexFormat);
			device->SetRenderState(D3DRS_ZENABLE, FALSE);
			device->SetRenderState(D3DRS_ZWRITEENABLE, FALSE);
			device->SetRenderState(D3DRS_STENCILENABLE, FALSE);
			device->SetRenderState(D3DRS_ALPHATESTENABLE, FALSE);
			device->SetRenderState(D3DRS_ALPHABLENDENABLE, TRUE);
			device->SetRenderState(D3DRS_SEPARATEALPHABLENDENABLE, FALSE);
			device->SetRenderState(D3DRS_BLENDOP, D3DBLENDOP_ADD);
			device->SetRenderState(D3DRS_SRCBLEND, additive ? D3DBLEND_ONE : D3DBLEND_SRCALPHA);
			device->SetRenderState(D3DRS_DESTBLEND, additive ? D3DBLEND_ONE : D3DBLEND_INVSRCALPHA);
			device->SetRenderState(D3DRS_CULLMODE, D3DCULL_NONE);
			device->SetRenderState(D3DRS_FILLMODE, D3DFILL_SOLID);
			device->SetRenderState(D3DRS_FOGENABLE, FALSE);
			device->SetRenderState(D3DRS_LIGHTING, FALSE);
			device->SetRenderState(D3DRS_SRGBWRITEENABLE, FALSE);
			device->SetRenderState(D3DRS_COLORWRITEENABLE,
				D3DCOLORWRITEENABLE_RED | D3DCOLORWRITEENABLE_GREEN | D3DCOLORWRITEENABLE_BLUE);
			device->SetSamplerState(0, D3DSAMP_ADDRESSU, D3DTADDRESS_CLAMP);
			device->SetSamplerState(0, D3DSAMP_ADDRESSV, D3DTADDRESS_CLAMP);
			device->SetSamplerState(0, D3DSAMP_MINFILTER, D3DTEXF_POINT);
			device->SetSamplerState(0, D3DSAMP_MAGFILTER, D3DTEXF_POINT);
			device->SetSamplerState(0, D3DSAMP_MIPFILTER, D3DTEXF_NONE);
			device->SetSamplerState(0, D3DSAMP_SRGBTEXTURE, FALSE);
		}

		bool uploadLights(IDirect3DDevice9 *device, const Simulation &simulation,
			unsigned positionRegister, unsigned colorRegister, float offsetX = 0.f)
		{
			float positions[MaxLights][4]{};
			float colors[MaxLights][4]{};
			unsigned count = 0;
			for (const auto &light : simulation.lights()) {
				if (count == MaxLights)
					break;
				if (!(light.intensity > 0.f) || !(light.radius > 0.f))
					continue;
				positions[count][0] = light.pos.x + offsetX;
				positions[count][1] = light.pos.y;
				positions[count][2] = 1.f / light.radius;
				positions[count][3] = light.backlight;
				colors[count][0] = light.color.r;
				colors[count][1] = light.color.g;
				colors[count][2] = light.color.b;
				colors[count][3] = light.intensity;
				++count;
			}
			return SUCCEEDED(device->SetPixelShaderConstantF(positionRegister, &positions[0][0], MaxLights))
				&& SUCCEEDED(device->SetPixelShaderConstantF(colorRegister, &colors[0][0], MaxLights));
		}
	}

	struct Renderer::Impl {
		IDirect3DDevice9 *device = nullptr; // borrowed, never retained across Reset
		IDirect3DPixelShader9 *sky = nullptr;
		IDirect3DPixelShader9 *material = nullptr;
		IDirect3DPixelShader9 *avatar = nullptr;
		std::unique_ptr<ScopedState> avatarState;
		std::unique_ptr<ScopedState> materialState;
		std::vector<Vertex> vertices;
		bool attempted = false;
		bool ready = false;
		unsigned maxPrimitives = 65535;
		std::string error;

		Impl() { vertices.reserve(MaxParticles * (MaxTrailSegments + 2) * 6
			+ MaxLights * 6 + Simulation::kMaxSkyGlows * 18); }
		~Impl() { clear(); }
		void clear()
		{
			avatarState.reset();
			materialState.reset();
			release(sky);
			release(material);
			release(avatar);
			device = nullptr;
			attempted = false;
			ready = false;
		}

		bool createShader(const DWORD *bytecode, IDirect3DPixelShader9 **output)
		{
			if (SUCCEEDED(device->CreatePixelShader(bytecode, output)))
				return true;
			error = "Rooftop firework pixel shader creation failed";
			return false;
		}
	};

	Renderer::Renderer() : _impl(std::make_unique<Impl>()) {}
	Renderer::~Renderer() = default;

	bool Renderer::ensureReady(IDirect3DDevice9 *device)
	{
		if (!device)
			return false;
		if (_impl->device != device) {
			_impl->clear();
			_impl->device = device;
			_impl->error.clear();
		}
		// No shader allocation or state block is attempted while minimized or
		// during a lost-device interval. Shader objects themselves survive Reset.
		if (FAILED(device->TestCooperativeLevel()))
			return false;
		if (_impl->attempted)
			return _impl->ready;
		_impl->attempted = true;
		D3DCAPS9 capabilities{};
		if (FAILED(device->GetDeviceCaps(&capabilities))
			|| capabilities.PixelShaderVersion < D3DPS_VERSION(3, 0)) {
			_impl->error = "Rooftop firework lighting requires pixel shader model 3.0";
			return false;
		}
		_impl->maxPrimitives = (std::max)(1u, static_cast<unsigned>(capabilities.MaxPrimitiveCount));
		// Use build-time bytecode so entering a night lobby never invokes
		// the shader compiler on the render thread.
		_impl->ready = _impl->createShader(ShaderBytecode::Sky, &_impl->sky)
			&& _impl->createShader(ShaderBytecode::Material, &_impl->material)
			&& _impl->createShader(ShaderBytecode::Avatar, &_impl->avatar);
		if (!_impl->ready) {
			release(_impl->sky);
			release(_impl->material);
			release(_impl->avatar);
		}
		return _impl->ready;
	}

	bool Renderer::isReady() const { return _impl->ready; }
	const std::string &Renderer::lastError() const { return _impl->error; }

	void Renderer::drawSky(IDirect3DDevice9 *device, const Simulation &simulation,
		float translateX, float translateY, float zoom)
	{
		if (!(zoom > 0.f) || !std::isfinite(zoom)
			|| !ensureReady(device)
			|| (simulation.particles().empty() && simulation.lights().empty()
				&& simulation.skyGlows().empty()))
			return;
		ScopedState state(device);
		if (!state.valid())
			return;
		const ScreenMap map(device);
		auto &vertices = _impl->vertices;
		vertices.clear();

		// Broad atmosphere stays within the four-light budget; local bloom
		// keeps fading naturally even when a new burst takes its light slot.
		unsigned lightCount = 0;
		for (const auto &light : simulation.lights()) {
			if (lightCount++ == MaxLights)
				break;
			if (light.rocket) {
				const float launchGlow = light.radius * 0.35f * zoom;
				appendQuad(vertices, map, light.pos.x * zoom + translateX,
					light.pos.y * zoom + translateY, launchGlow, 0, 0, launchGlow,
					color(light.color, light.intensity * 0.22f), 2);
				continue;
			}
			const float atmosphere = light.radius * 0.70f * zoom;
			appendQuad(vertices, map, light.pos.x * zoom + translateX,
				light.pos.y * zoom + translateY, atmosphere, 0, 0, atmosphere,
				color(light.color, light.intensity * 0.26f), 2);
		}
		for (const auto &light : simulation.skyGlows()) {
			if(light.ignition>0.f) {
				const float flare=light.radius*.20f*zoom,core=light.radius*.045f*zoom;
				appendQuad(vertices,map,light.pos.x*zoom+translateX,light.pos.y*zoom+translateY,
					flare,0,0,flare,color(light.color,light.ignition*.22f),2);
				const RGB hot{1.f,.94f+.05f*light.color.g,.88f+.10f*light.color.b};
				appendQuad(vertices,map,light.pos.x*zoom+translateX,light.pos.y*zoom+translateY,
					core,0,0,core,color(hot,light.ignition*.70f));
			}
			const float radius = light.radius * 0.14f * zoom * light.visualScale;
			appendQuad(vertices, map, light.pos.x * zoom + translateX,
				light.pos.y * zoom + translateY, radius, 0, 0, radius,
				color(light.color, light.intensity * 0.285f));
		}

		unsigned count = 0;
		for (const auto &particle : simulation.particles()) {
			if(particle.age<0.f)continue;
			if (count++ == MaxParticles)
				break;
			const float progress = clamp01(particle.age / (std::max)(particle.lifetime, 0.001f));
			const float remaining = 1.f - progress;
			// A short hot onset, then a long fading tail. No flickering random
			// alpha is introduced at render frequency.
			const float baseBrightness = (particle.rocket ? 0.42f
				: (std::min)(1.f, remaining * 2.9f) * (0.60f + remaining * 0.40f))
				* (std::max)(0.f, particle.depthBrightness);
			float headBrightness = baseBrightness * clamp01(particle.shimmer);
			const float cooling=particleCoolingScale(particle);
			const float sx = particle.pos.x * zoom + translateX;
			const float sy = particle.pos.y * zoom + translateY;
			const float radius = (std::max)(0.55f, particle.size) * zoom * (particle.rocket ? 3.2f : 3.8f)*cooling;
			const float coveredRadius=(std::max)(.85f,radius);
			headBrightness*=radius*radius/(coveredRadius*coveredRadius);
			const float trailScale = (std::max)(0.f, (std::min)(3.f, particle.trailScale))*cooling;
			const float trailSeconds = (std::min)(particle.age,
				(particle.rocket ? 0.10f : 0.24f) * trailScale);
			float dx = (particle.pos.x - particle.previous.x) * zoom * trailScale
				+ particle.velocity.x * trailSeconds * zoom;
			float dy = (particle.pos.y - particle.previous.y) * zoom * trailScale
				+ particle.velocity.y * trailSeconds * zoom;
			float length = std::sqrt(dx * dx + dy * dy);
			const float maxLength = (particle.rocket ? 32.f : 60.f) * zoom * trailScale;
			if (length > maxLength && length > 0) {
				dx *= maxLength / length;
				dy *= maxLength / length;
				length = maxLength;
			}
			const unsigned historyCount = (std::min)(static_cast<unsigned>(particle.historyCount),
				static_cast<unsigned>(particle.history.size()));
			const bool curved = historyCount > 1;
			// Cull against the complete historical tail before constructing
			// any ribbon vertices: a visible old tail may have an offscreen head.
			const float margin = radius + length;
			if (curved) {
				float left = sx, right = sx, top = sy, bottom = sy;
				for (unsigned i = 0; i < historyCount; ++i) {
					const float x = particle.history[i].x * zoom + translateX;
					const float y = particle.history[i].y * zoom + translateY;
					left = (std::min)(left, x); right = (std::max)(right, x);
					top = (std::min)(top, y); bottom = (std::max)(bottom, y);
				}
				if (right + radius < 0 || left - radius > 640 || bottom + radius < 0 || top - radius > 480)
					continue;
				appendCurvedTrail(vertices, map, particle, translateX, translateY, zoom,
					radius * 0.60f, baseBrightness * (particle.headGlow>1.5f?0.55f:0.88f), historyCount);
			} else if (sx + margin < 0 || sx - margin > 640
				|| sy + margin < 0 || sy - margin > 480) {
				continue;
			} else if (length > 0.8f) {
				const float width = (std::max)(.75f,radius * 0.60f);
				appendQuad(vertices, map, sx - dx * 0.50f, sy - dy * 0.50f,
					-dy / length * width, dx / length * width,
					dx * 0.50f, dy * 0.50f,
					color(particle.color, baseBrightness * clamp01(particle.trailVisibility) * 0.88f * radius * .60f / width), true);
			}
			const RGB tip=particle.color;
			if(particle.coloredHalo>0.f)
				appendQuad(vertices,map,sx,sy,radius*1.8f,0,0,radius*1.8f,
					color(particle.color,headBrightness*particle.coloredHalo*.23f),2);
			appendQuad(vertices, map, sx, sy, coveredRadius, 0, 0, coveredRadius,
				color(tip, headBrightness*particle.headGlow));
		}
		if (vertices.empty())
			return;
		setDrawingState(device, true);
		device->SetTexture(0, nullptr);
		if (SUCCEEDED(device->SetPixelShader(_impl->sky))) {
			// Normally one batch; very old devices can impose a lower per-draw
			// primitive cap. Chunk by that cap, never by individual star.
			for (std::size_t first = 0; first < vertices.size();) {
				const UINT primitives = static_cast<UINT>((std::min)(
					vertices.size() / 3 - first / 3, static_cast<std::size_t>(_impl->maxPrimitives)));
				device->DrawPrimitiveUP(D3DPT_TRIANGLELIST, primitives, vertices.data() + first, sizeof(Vertex));
				first += static_cast<std::size_t>(primitives) * 3;
			}
		}
	}

	void Renderer::drawMaterial(IDirect3DDevice9 *device, const Simulation &simulation,
		IDirect3DTexture9 *texture, float worldW, float worldH,
		float screenX, float screenY, float screenW, float screenH)
	{
		if (!texture || simulation.lights().empty() || !(worldW > 0.f) || !(worldH > 0.f)
			|| !(screenW > 0.f) || !(screenH > 0.f) || !ensureReady(device))
			return;
		ScopedState state(device);
		if (!state.valid())
			return;
		D3DSURFACE_DESC description{};
		if (FAILED(texture->GetLevelDesc(0, &description)) || !description.Width || !description.Height)
			return;
		const float constants[] = {worldW, worldH, 1.f / description.Width, 1.f / description.Height};
		const SceneLighting scene;
		const float roofBand[] = {scene.roofFadeStart, scene.roofFadeEnd, 1.f, 0.f};
		setDrawingState(device, false);
		const float materialMode[] = {0.f, 0.f, 0.f, 0.f};
		if (FAILED(device->SetPixelShader(_impl->material))
			|| FAILED(device->SetPixelShaderConstantF(0, constants, 1))
			|| FAILED(device->SetPixelShaderConstantF(10, materialMode, 1))
			|| FAILED(device->SetPixelShaderConstantF(9, roofBand, 1))
			|| !uploadLights(device, simulation, 1, 5))
			return;
		device->SetTexture(0, texture);
		const ScreenMap map(device);
		const Vertex vertices[] = {
			map.vertex(screenX, screenY, 0xffffffff, 0, 0),
			map.vertex(screenX + screenW, screenY, 0xffffffff, 1, 0),
			map.vertex(screenX + screenW, screenY + screenH, 0xffffffff, 1, 1),
			map.vertex(screenX, screenY + screenH, 0xffffffff, 0, 1)
		};
		device->DrawPrimitiveUP(D3DPT_TRIANGLEFAN, 2, vertices, sizeof(Vertex));
	}

	bool Renderer::beginMaterial(IDirect3DDevice9 *device, const Simulation &simulation,
		float worldW, float worldH, float textureW, float textureH, SceneLighting scene)
	{
		endMaterial(device);
		if ((!scene.applyNightAmbient && simulation.lights().empty()) || !(worldW > 0.f) || !(worldH > 0.f)
			|| !(textureW > 0.f) || !(textureH > 0.f) || !ensureReady(device))
			return false;
		auto state = std::make_unique<ScopedState>(device);
		if (!state->valid())
			return false;
		setDrawingState(device, false);
		const float constants[] = {worldW, worldH, 1.f / textureW, 1.f / textureH};
		const bool flash = scene.flashEnabled && !simulation.lights().empty();
		const float roofBand[] = {scene.roofFadeStart, scene.roofFadeEnd,
			flash ? 1.f : (scene.flashEnabled ? -1.f : 0.f), scene.applyNightAmbient ? 1.f : 0.f};
		const float materialMode[] = {scene.simpleMaterial ? 1.f : 0.f, 0.f, 0.f, 0.f};
		if (FAILED(device->SetPixelShader(_impl->material))
			|| FAILED(device->SetPixelShaderConstantF(0, constants, 1))
			|| FAILED(device->SetPixelShaderConstantF(10, materialMode, 1))
			|| FAILED(device->SetPixelShaderConstantF(9, roofBand, 1))
			|| (flash && !uploadLights(device, simulation, 1, 5, scene.offsetX)))
			return false;
		_impl->materialState = std::move(state);
		return true;
	}

	void Renderer::endMaterial(IDirect3DDevice9 *)
	{
		_impl->materialState.reset();
	}

	bool Renderer::beginAvatar(IDirect3DDevice9 *device, const Simulation &simulation,
		float worldX, float worldY, float textureW, float textureH,
		float rectL, float rectT, float rectW, float rectH,
		bool mirrorX, float worldHeight, float offsetX)
	{
		endAvatar(device);
		if (worldY >= RoofEnd || simulation.lights().empty()
			|| !(textureW > 0.f) || !(textureH > 0.f) || !(rectW > 0.f) || !(rectH > 0.f)
			|| !(worldHeight > 0.f) || !ensureReady(device))
			return false;
		// Avoid a shader/state block entirely when flashes cannot reach this
		// character (for example while walking along another part of the roof).
		bool illuminated = false;
		for (const auto &light : simulation.lights()) {
			const float dx = light.pos.x + offsetX - worldX;
			const float dy = light.pos.y - (worldY - worldHeight * 0.5f);
			if (light.intensity > 0.008f && light.radius > 0.f
				&& dx * dx + dy * dy < light.radius * light.radius) {
				illuminated = true;
				break;
			}
		}
		if (!illuminated)
			return false;
		auto state = std::make_unique<ScopedState>(device);
		if (!state->valid())
			return false;
		setDrawingState(device, false);
		const float constants[][4] = {
			{rectL / textureW, rectT / textureH, (rectL + rectW) / textureW, (rectT + rectH) / textureH},
			{1.f / textureW, 1.f / textureH, worldHeight * rectW / rectH, worldHeight},
			{worldX, worldY, mirrorX ? -1.f : 1.f, 0.f}
		};
		if (FAILED(device->SetPixelShader(_impl->avatar))
			|| FAILED(device->SetPixelShaderConstantF(0, &constants[0][0], 3))
			|| !uploadLights(device, simulation, 3, 7, offsetX))
			return false;
		_impl->avatarState = std::move(state);
		return true;
	}

	void Renderer::endAvatar(IDirect3DDevice9 *)
	{
		_impl->avatarState.reset();
	}
}

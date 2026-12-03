#pragma once

#include <memory>
#include <string>

struct IDirect3DDevice9;
struct IDirect3DTexture9;

namespace RooftopFX {
	class Simulation;

	struct SceneLighting {
		float offsetX = 0.f;
		float roofFadeStart = 1180.f;
		float roofFadeEnd = 1220.f;
		bool applyNightAmbient = false;
		bool flashEnabled = true;
		bool simpleMaterial = false;
	};
	inline constexpr SceneLighting MansionV2Lighting{224.f, 1066.f, 1098.f, true};

	// GPU resources are shaders only: no default-pool textures/buffers remain
	// alive across the game's device Reset. All positions use lobby world units
	// or the game's logical 640 x 480 screen coordinates.
	class Renderer {
	public:
		Renderer();
		~Renderer();
		Renderer(const Renderer &) = delete;
		Renderer &operator=(const Renderer &) = delete;

		bool ensureReady(IDirect3DDevice9 *device);
		bool isReady() const;
		const std::string &lastError() const;

		void drawSky(IDirect3DDevice9 *device, const Simulation &simulation,
			float translateX, float translateY, float zoom);

		// Replace the material shading while its normal sprite draws. Calling
		// texture.activate() before beginMaterial keeps Soku's texture cache
		// synchronized with the state block, as with beginAvatar.
		bool beginMaterial(IDirect3DDevice9 *device, const Simulation &simulation,
			float worldW, float worldH, float textureW, float textureH, SceneLighting scene = {});
		void endMaterial(IDirect3DDevice9 *device);

		// Standalone material draw for render verification. The normal sprite
		// must not also be drawn when this replaces it.
		void drawMaterial(IDirect3DDevice9 *device, const Simulation &simulation,
			IDirect3DTexture9 *texture, float worldW, float worldH,
			float screenX, float screenY, float screenW, float screenH);

		// worldX/Y are the feet's centre. The frame rectangle uses atlas texels;
		// worldHeight includes the avatar's scale, but excludes camera zoom.
		// The caller draws its normal sprite between beginAvatar/endAvatar.
		// A false result leaves the original sprite and D3D state untouched.
		bool beginAvatar(IDirect3DDevice9 *device, const Simulation &simulation,
			float worldX, float worldY, float textureW, float textureH,
			float rectL, float rectT, float rectW, float rectH,
			bool mirrorX, float worldHeight, float offsetX = 0.f);
		void endAvatar(IDirect3DDevice9 *device);

	private:
		struct Impl;
		std::unique_ptr<Impl> _impl;
	};
}

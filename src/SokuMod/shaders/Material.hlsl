sampler2D artwork : register(s0);
float4 geometry : register(c0); // world width/height; texture texel size
float4 lightPosition[4] : register(c1); // x, y, inverse radius, backlight amount
float4 lightColor[4] : register(c5); // rgb, intensity
float4 roofBand : register(c9); // fade start/end in world coordinates, 1: flashes, -1: show between flashes, 0: idle; interior night flag
float4 materialMode : register(c10); // x: simple mansion artwork


// Window groups in the mansion-v2 artwork, on an 820 x 635 reference grid.
bool inWindowGroup(float2 p, float4 bounds)
{
	return all(p >= bounds.xy) && all(p < bounds.zw);
}

// Approximate the inside edge of the east entry's pointed stained-glass window.
bool eastEntryPane(float2 p)
{
	float halfWidth = 8.0 * sqrt(saturate((p.y - 501.0) / 10.55)) - 0.25;
	return p.y < 535.0 && abs(p.x - 728.3) < halfWidth;
}

float3 windowNight(float2 p, float3 rgb, float3 lit)
{
	bool glass = inWindowGroup(p, float4(82, 283, 286, 314))
		|| inWindowGroup(p, float4(332, 280, 488, 312))
		|| inWindowGroup(p, float4(602, 277, 685, 310))
		|| inWindowGroup(p, float4(72, 338, 88, 369))
		|| inWindowGroup(p, float4(278, 338, 322, 369))
		|| inWindowGroup(p, float4(506, 338, 523, 369))
		|| inWindowGroup(p, float4(621, 334, 660, 354))
		|| inWindowGroup(p, float4(612, 441, 690, 478))
		|| inWindowGroup(p, float4(87, 502, 109, 537))
		|| inWindowGroup(p, float4(550, 501, 609, 537));
	// Some painted panes use golden daylight rather than blue sky.
	bool warmGlass = inWindowGroup(p, float4(105, 234, 120, 258))
		|| inWindowGroup(p, float4(351, 184, 360, 213))
		|| inWindowGroup(p, float4(462, 184, 471, 213))
		|| inWindowGroup(p, float4(676, 227, 696, 256))
		|| inWindowGroup(p, float4(87, 449, 112, 479))
		|| inWindowGroup(p, float4(161, 448, 188, 479))
		|| inWindowGroup(p, float4(238, 449, 265, 479))
		|| inWindowGroup(p, float4(503, 449, 524, 473))
		|| inWindowGroup(p, float4(607, 441, 696, 478));
	float cool = smoothstep(0.0, 0.16, max(rgb.g, rgb.b) - rgb.r);
	float warm = smoothstep(0.45, 0.72, rgb.g) *
		smoothstep(0.48, 0.77, rgb.g / max(rgb.r, 0.01));
	float outdoor = max(glass ? cool : 0.0, warmGlass ? max(cool, warm) : 0.0);
	if (eastEntryPane(p))
		outdoor = max(outdoor, smoothstep(0.23, 0.51, max(rgb.g, rgb.b)));
	float luminance = dot(rgb, float3(0.299, 0.587, 0.114));
	return lerp(lit, luminance * float3(0.23, 0.34, 0.56), outdoor);
}

float3 removeEntrySunlight(float2 p, float3 rgb)
{
	// The east entry panel has sunlight painted into its red brick. Isolate
	// the warm brick highlights without replacing the window, roses or trim.
	if (!inWindowGroup(p, float4(698, 501, 752, 528)) || eastEntryPane(p))
		return rgb;
	float wall = smoothstep(0.20, 0.30, rgb.r - rgb.g)
		* smoothstep(0.15, 0.28, rgb.r - rgb.b);
	// Unlit red brick follows a much warmer red-to-green ratio than the
	// overpainted rays. Remove the excess while keeping the mortar texture.
	float excess = saturate(rgb.g - (0.24 * rgb.r + 0.095));
	return max(0.0, rgb - wall * excess * float3(1.68, 1.43, 0.82));
}

float lampGlow(float2 p, float2 lamp)
{
	float2 delta = (p - lamp) / float2(38.0, 23.0);
	float falloff = saturate(1.0 - dot(delta, delta));
	return falloff * falloff;
}

float3 lightInterior(float2 p, float3 rgb, float indoor)
{
	// Work one room row at a time; there is no light across a floor slab.
	// Anchor each pool to a painted fixture rather than to a nearby window.
	float glow = 0.0;
	if (p.y >= 275.0 && p.y < 320.0) {
		glow = max(max(lampGlow(p, float2(365, 296)), lampGlow(p, float2(455, 296))),
			max(lampGlow(p, float2(576, 286)), lampGlow(p, float2(709, 287))));
	} else if (p.y >= 329.0 && p.y < 376.0) {
		glow = max(lampGlow(p, float2(432, 356)), lampGlow(p, float2(650, 354)));
	} else if (p.y >= 384.0 && p.y < 435.0) {
		glow = max(max(lampGlow(p, float2(139, 405)), lampGlow(p, float2(175, 405))),
			max(lampGlow(p, float2(327, 397)), lampGlow(p, float2(440, 397))));
	} else if (p.y >= 442.0 && p.y < 490.0) {
		glow = max(max(lampGlow(p, float2(74, 459)), lampGlow(p, float2(124, 459))),
			max(lampGlow(p, float2(224, 459)), lampGlow(p, float2(274, 459))));
	} else if (p.y >= 498.0 && p.y < 550.0) {
		glow = max(max(lampGlow(p, float2(126, 511)), lampGlow(p, float2(269, 511))),
			max(lampGlow(p, float2(358, 510)), lampGlow(p, float2(463, 510))));
		glow = max(glow, max(lampGlow(p, float2(617, 512)), lampGlow(p, float2(697, 512))));
	}
	// Light the painted surfaces rather than adding a pale haze to dark pixels.
	return saturate(rgb * (1.0 + 0.12 * indoor * (1.0 - rgb) + glow * float3(0.36, 0.26, 0.14)));
}

float softEdge(float2 uv, float2 offset, float alpha)
{
	float neighbours = tex2D(artwork, uv + offset).a * 0.44
		+ tex2D(artwork, uv + offset * 3.0).a * 0.35
		+ tex2D(artwork, uv + offset * 6.0).a * 0.21;
	return saturate(alpha - neighbours);
}

float3 rooftopLantern(float2 uv)
{
	float2 art = uv * float2(1632.0, 1264.0);
	float dx = min(min(abs(art.x-255), abs(art.x-425)), min(abs(art.x-695), abs(art.x-935)));
	dx = min(dx, min(abs(art.x-1230), abs(art.x-1380)));
	float dy = abs(art.y - 491.0);
	float pane = (1.0 - smoothstep(2.1, 3.6, dx)) *
		(1.0 - smoothstep(2.6, 4.0, dy));
	float halo = saturate(1.0 - dot(float2(dx/13.0, dy/12.0), float2(dx/13.0, dy/12.0)));
	// Light the roof from the elevator lintels down to the deck, with a warmer pool beneath each lamp.
	float deck = smoothstep(461.0, 490.0, art.y) * (1.0 - smoothstep(530.0, 535.0, art.y));
	deck *= smoothstep(117.0, 140.0, art.x) * (1.0 - smoothstep(1485.0, 1508.0, art.x));
	float pool = 1.0 - smoothstep(12.0, 70.0, dx);
	return pane * float3(0.60, 0.38, 0.17) + halo * halo * float3(0.15, 0.083, 0.032)
		+ deck * (float3(0.078, 0.052, 0.036) + pool * float3(0.075, 0.042, 0.018));
}

float4 main(float2 uv : TEXCOORD0, float4 tint : COLOR0) : COLOR0
{
	float4 original = tex2D(artwork, uv);
	float2 world = uv * geometry.xy;
	// The exterior ends at the rooftop. No flash is painted into the rooms.
	float roof = 1.0 - smoothstep(roofBand.x, roofBand.y, world.y);
	float3 interior = lerp(float3(1.0, 1.0, 1.0), float3(245.0, 247.0, 252.0) / 255.0, roofBand.w);
	float3 color = original.rgb;
	if (roofBand.w > 0.0 && materialMode.x == 0.0) {
		float2 p = uv * float2(820.0, 635.0);
		float3 room = lightInterior(p, removeEntrySunlight(p, color), 1.0 - roof);
		color = windowNight(p, color, room);
	}
	float4 base = float4(color * lerp(interior, tint.rgb, roof),
	                     original.a * tint.a);
	// Emission is added after ambient tint and firework shadow.
	float3 emission = roofBand.w > 0.0 && roofBand.z == 0.0 ? rooftopLantern(uv) : float3(0.0, 0.0, 0.0);
	if (roof <= 0.0 || roofBand.z <= 0.0)
		return float4(saturate(base.rgb + emission), base.a);
	float3 light = 0.0;
	float3 rim = 0.0;
	float powerSum = 0.0;
	float eL = softEdge(uv, float2(-geometry.z, 0), original.a);
	float eR = softEdge(uv, float2( geometry.z, 0), original.a);
	float eT = softEdge(uv, float2(0, -geometry.w), original.a);
	float eB = softEdge(uv, float2(0,  geometry.w), original.a);
	float eTL = softEdge(uv, -geometry.zw, original.a);
	float eTR = softEdge(uv, float2( geometry.z, -geometry.w), original.a);
	float eBL = softEdge(uv, float2(-geometry.z,  geometry.w), original.a);
	float eBR = softEdge(uv, geometry.zw, original.a);
	[loop] for (int i = 0; i < 4; ++i) {
		float2 delta = lightPosition[i].xy - world;
		float distanceToLight = length(delta);
		float relativeDistance = distanceToLight * lightPosition[i].z;
		float falloff = saturate(1.0 - relativeDistance * relativeDistance);
		falloff *= falloff;
		float power = lightColor[i].a * falloff;
		light += lightColor[i].rgb * power;
		powerSum += power * lightPosition[i].w;
		float2 direction = delta / max(distanceToLight, 0.001);
		float edge = max(max(eL * saturate(-direction.x), eR * saturate(direction.x)),
			max(eT * saturate(-direction.y), eB * saturate(direction.y)));
		edge = max(edge, eTL * saturate(dot(direction, float2(-0.707107, -0.707107))));
		edge = max(edge, eTR * saturate(dot(direction, float2( 0.707107, -0.707107))));
		edge = max(edge, eBL * saturate(dot(direction, float2(-0.707107,  0.707107))));
		edge = max(edge, eBR * saturate(dot(direction, float2( 0.707107,  0.707107))));
		rim += lightColor[i].rgb * power * edge;
	}
	// Backlit walls retain paint and brick detail. Soft silhouette light and
	// a modest diffuse reflection share the same flash as the avatars/sky.
	float shadow = 1.0 - 0.82 * saturate(powerSum * 1.70) * roof;
	float3 reflected = light * sqrt(saturate(base.rgb)) * 0.055;
	float3 shaded = base.rgb * shadow + (reflected + rim * 1.05) * roof;
	// Scale RGB together rather than clipping each channel to white.
	shaded /= max(1.0, max(shaded.r, max(shaded.g, shaded.b)));
	return float4(saturate(shaded + emission), base.a);
}

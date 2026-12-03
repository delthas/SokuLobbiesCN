sampler2D atlas : register(s0);
float4 frame : register(c0); // UV rectangle (inclusive borders)
float4 geometry : register(c1); // texel size, world width/height
float4 placement : register(c2); // feet x/y, mirrored UV sign, unused
float4 lightPosition[4] : register(c3);
float4 lightColor[4] : register(c7);

float2 boundedUV(float2 uv)
{
	return clamp(uv, frame.xy + geometry.xy * 0.5,
		frame.zw - geometry.xy * 0.5);
}

float frameAlpha(float2 uv)
{
	float2 inside = step(frame.xy, uv) * step(uv, frame.zw);
	return tex2D(atlas, boundedUV(uv)).a * inside.x * inside.y;
}

float softFrameEdge(float2 uv, float2 offset, float alpha)
{
	float neighbours = frameAlpha(uv + offset) * 0.44
		+ frameAlpha(uv + offset * 2.0) * 0.35
		+ frameAlpha(uv + offset * 3.0) * 0.21;
	return saturate(alpha - neighbours);
}

float4 main(float2 uv : TEXCOORD0, float4 tint : COLOR0) : COLOR0
{
	float4 base = tex2D(atlas, boundedUV(uv)) * tint;
	float2 local = (uv - frame.xy) / max(frame.zw - frame.xy, 0.000001);
	float2 world = placement.xy + float2(
		(local.x - 0.5) * geometry.z * placement.z,
		(local.y - 1.0) * geometry.w);

	// Neighbours are bounded to this animation frame. In particular, a
	// packed adjacent animation frame can never produce a false outline.
	float alpha = frameAlpha(uv);
	float eL = softFrameEdge(uv, float2(-geometry.x, 0), alpha);
	float eR = softFrameEdge(uv, float2( geometry.x, 0), alpha);
	float eT = softFrameEdge(uv, float2(0, -geometry.y), alpha);
	float eB = softFrameEdge(uv, float2(0,  geometry.y), alpha);
	float eTL = softFrameEdge(uv, -geometry.xy, alpha);
	float eTR = softFrameEdge(uv, float2(geometry.x, -geometry.y), alpha);
	float eBL = softFrameEdge(uv, float2(-geometry.x, geometry.y), alpha);
	float eBR = softFrameEdge(uv, geometry.xy, alpha);
	float powerSum = 0.0;
	float3 rim = 0.0;
	[unroll] for (int i = 0; i < 4; ++i) {
		float2 delta = lightPosition[i].xy - world;
		float distanceToLight = length(delta);
		float relativeDistance = distanceToLight * lightPosition[i].z;
		float falloff = saturate(1.0 - relativeDistance * relativeDistance);
		falloff *= falloff;
		float power = lightColor[i].a * falloff;
		float2 direction = delta / max(distanceToLight, 0.001);
		direction.x *= placement.z;
		float edge = max(max(eL * saturate(-direction.x), eR * saturate(direction.x)),
			max(eT * saturate(-direction.y), eB * saturate(direction.y)));
		edge = max(edge, eTL * saturate(dot(direction, float2(-0.707107, -0.707107))));
		edge = max(edge, eTR * saturate(dot(direction, float2( 0.707107, -0.707107))));
		edge = max(edge, eBL * saturate(dot(direction, float2(-0.707107,  0.707107))));
		edge = max(edge, eBR * saturate(dot(direction, float2( 0.707107,  0.707107))));
		rim += lightColor[i].rgb * power * edge * 1.15;
		powerSum += power * lightPosition[i].w;
	}
	float roof = 1.0 - smoothstep(1180.0, 1220.0, placement.y);
	// Backlighting increases silhouette contrast; the rim alone takes the
	// firework colour. Alpha blending stays normal, including translucent art.
	float silhouette = 1.0 - 0.92 * saturate(powerSum * 1.95) * roof;
	float3 shaded = base.rgb * silhouette;
	shaded += rim * roof * (0.65 + base.rgb * 0.35);
	// Scale RGB together rather than clipping each channel to white.
	shaded /= max(1.0, max(shaded.r, max(shaded.g, shaded.b)));
	return float4(shaded, base.a);
}

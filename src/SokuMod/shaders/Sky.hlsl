float4 main(float2 uv : TEXCOORD0, float4 tint : COLOR0) : COLOR0
{
	// Integrate narrow Gaussian cores over a pixel footprint. Point sampling
	// makes subpixel stars and diagonal wires alternate between bright/dark.
	float2 footprintX = ddx(uv) * 2.0;
	float2 footprintY = ddy(uv) * 2.0;
	float2 variance = (footprintX * footprintX + footprintY * footprintY) / 12.0;
	// Atmosphere uses only a broad, soft coloured glow, without a white core.
	if (uv.x > 3.5) {
		float2 q = float2(uv.x - 4.0, uv.y) * 2.0 - 1.0;
		float r2 = dot(q, q);
		float edge = saturate(1.0 - r2);
		return float4(tint.rgb * tint.a * exp2(-3.6 * r2) * edge * edge, 0.0);
	}
	// U in [2,3] marks a continuous streak; V runs from old tail to head.
	// Taper here (rather than in geometry) so straight and curved trails
	// have the same cooling profile, independent of ribbon segmentation.
	if (uv.x > 1.5) {
		float ageAlong = saturate(uv.y);
		float heat = sqrt(ageAlong);
		// Preserve full width at the bright head. The oldest embers narrow
		// to 22%; exponent 0.85 also narrows the former linear ribbon's
		// middle slightly without losing readable fans and flower arcs.
		float widthMix = 0.22 + 0.78 * pow(ageAlong, 0.85);
		float across = ((uv.x - 2.0) * 2.0 - 1.0) / widthMix;
		float cross2 = across * across;
		float along = pow(ageAlong, 0.68);
		float filter = 1.0 + 27.7259 * variance.x / (widthMix * widthMix);
		float core = exp2(-20.0 * cross2 / filter) * rsqrt(filter);
		float bloom = exp2(-3.5 * cross2) * saturate(1.0 - cross2);
		// Older sparks keep their emitted hue instead of a white wire core.
		float3 hot = lerp(tint.rgb, float3(1.0, 0.96, 0.88), 0.05 + 0.11 * heat);
		return float4((hot * core * 1.18 + tint.rgb * bloom * 0.26) * along * tint.a, 0.0);
	}
	float2 q = uv * 2.0 - 1.0;
	float r2 = dot(q, q);
	float cut = saturate(1.0 - r2);
	float halo = exp2(-5.5 * r2) * cut * cut * 0.40;
	float2 filter = 1.0 + 72.0873 * variance;
	float core = exp2(-52.0 * dot(q * q, 1.0 / filter)) * rsqrt(filter.x * filter.y) * cut * 1.45;
	float3 hot = lerp(tint.rgb, float3(1.0, 0.99, 0.97), 0.28);
	return float4((tint.rgb * halo + hot * core) * tint.a, 0.0);
}

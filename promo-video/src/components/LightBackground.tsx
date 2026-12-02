import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";

export const LightBackground: React.FC = () => {
  const frame = useCurrentFrame();

  const amberX = interpolate(frame, [0, 675, 1350], [22, 74, 28]);
  const amberY = interpolate(frame, [0, 675, 1350], [24, 34, 72]);
  const indigoX = interpolate(frame, [0, 675, 1350], [78, 26, 72]);
  const indigoY = interpolate(frame, [0, 675, 1350], [72, 62, 24]);

  return (
    <AbsoluteFill style={{ backgroundColor: "#FAFAF8", overflow: "hidden" }}>
      {/* Subtle Drifting Warm-Amber Glow */}
      <div
        style={{
          position: "absolute",
          left: `${amberX}%`,
          top: `${amberY}%`,
          width: 980,
          height: 980,
          transform: "translate(-50%, -50%)",
          background:
            "radial-gradient(circle, rgba(250, 204, 21, 0.16) 0%, rgba(250, 204, 21, 0.04) 48%, transparent 72%)",
          filter: "blur(28px)",
          pointerEvents: "none",
        }}
      />

      {/* Subtle Drifting Indigo Glow */}
      <div
        style={{
          position: "absolute",
          left: `${indigoX}%`,
          top: `${indigoY}%`,
          width: 920,
          height: 920,
          transform: "translate(-50%, -50%)",
          background:
            "radial-gradient(circle, rgba(99, 102, 241, 0.08) 0%, rgba(99, 102, 241, 0.02) 50%, transparent 72%)",
          filter: "blur(30px)",
          pointerEvents: "none",
        }}
      />

      {/* Crisp Editorial Dot Matrix */}
      <div
        style={{
          position: "absolute",
          inset: 0,
          backgroundImage: "radial-gradient(rgba(17, 19, 24, 0.07) 1px, transparent 1px)",
          backgroundSize: "34px 34px",
          maskImage:
            "radial-gradient(ellipse 85% 82% at 50% 50%, rgba(0,0,0,0.85) 35%, transparent 100%)",
          pointerEvents: "none",
        }}
      />
    </AbsoluteFill>
  );
};

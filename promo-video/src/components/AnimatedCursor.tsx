import React from "react";
import { Easing, interpolate, useCurrentFrame } from "remotion";

export interface CursorWaypoint {
  frame: number;
  x: number;
  y: number;
}

interface AnimatedCursorProps {
  waypoints: CursorWaypoint[];
  clickFrames?: number[];
  enterFrame?: number;
  exitFrame?: number;
}

export const AnimatedCursor: React.FC<AnimatedCursorProps> = ({
  waypoints,
  clickFrames = [],
  enterFrame = 0,
  exitFrame = 9999,
}) => {
  const frame = useCurrentFrame();

  if (waypoints.length === 0 || frame < enterFrame || frame > exitFrame) {
    return null;
  }

  const frames = waypoints.map((w) => w.frame);
  const xs = waypoints.map((w) => w.x);
  const ys = waypoints.map((w) => w.y);

  const x =
    waypoints.length === 1
      ? xs[0]
      : interpolate(frame, frames, xs, {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
          easing: Easing.inOut(Easing.cubic),
        });

  const y =
    waypoints.length === 1
      ? ys[0]
      : interpolate(frame, frames, ys, {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
          easing: Easing.inOut(Easing.cubic),
        });

  // Check active click compression & ripple
  let pressScale = 1;
  let activeRipple: { progress: number } | null = null;

  for (const cf of clickFrames) {
    const dt = frame - cf;
    if (dt >= -2 && dt <= 4) {
      pressScale = interpolate(dt, [-2, 1, 4], [1, 0.84, 1], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      });
    }
    if (dt >= 0 && dt <= 20) {
      activeRipple = { progress: dt / 20 };
    }
  }

  const fadeIn = interpolate(frame, [enterFrame, enterFrame + 8], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const fadeOut = interpolate(frame, [exitFrame - 8, exitFrame], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <div
      style={{
        position: "absolute",
        left: x,
        top: y,
        zIndex: 60,
        pointerEvents: "none",
        opacity: fadeIn * fadeOut,
      }}
    >
      {activeRipple && (
        <div
          style={{
            position: "absolute",
            left: -24,
            top: -24,
            width: 48,
            height: 48,
            borderRadius: "50%",
            border: "2.5px solid #6366F1",
            backgroundColor: "rgba(250, 204, 21, 0.25)",
            transform: `scale(${0.35 + activeRipple.progress * 1.45})`,
            opacity: 1 - activeRipple.progress,
          }}
        />
      )}

      <svg
        width="34"
        height="34"
        viewBox="0 0 28 28"
        style={{
          transform: `scale(${pressScale})`,
          transformOrigin: "4px 4px",
          filter: "drop-shadow(0 8px 14px rgba(17, 19, 24, 0.28))",
        }}
      >
        <path
          d="M5 3L23 13.5L14.5 16L11.5 24.5L5 3Z"
          fill="#111318"
          stroke="#FFFFFF"
          strokeWidth="2.2"
          strokeLinejoin="round"
        />
      </svg>
    </div>
  );
};

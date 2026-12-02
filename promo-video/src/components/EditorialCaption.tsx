import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";

interface EditorialCaptionProps {
  text: string;
  accentWord?: string;
  delayFrames?: number;
}

export const EditorialCaption: React.FC<EditorialCaptionProps> = ({
  text,
  accentWord,
  delayFrames = 8,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const enter = spring({
    frame: Math.max(0, frame - delayFrames),
    fps,
    config: { damping: 18, stiffness: 180 },
  });

  const fadeOut = interpolate(
    frame,
    [durationInFrames - 10, durationInFrames - 1],
    [1, 0],
    { extrapolateLeft: "clamp", extrapolateRight: "clamp" }
  );

  const words = text.split(" ");

  return (
    <div
      style={{
        position: "absolute",
        bottom: 24,
        left: 0,
        right: 0,
        display: "flex",
        justifyContent: "center",
        pointerEvents: "none",
        zIndex: 55,
        opacity: enter * fadeOut,
        transform: `translateY(${interpolate(enter, [0, 1], [12, 0])}px)`,
      }}
    >
      <div
        style={{
          backgroundColor: "rgba(17, 19, 24, 0.94)",
          border: "1px solid rgba(255, 255, 255, 0.14)",
          boxShadow: "0 14px 36px rgba(17, 19, 24, 0.22)",
          borderRadius: 999,
          padding: "10px 26px",
          display: "flex",
          alignItems: "center",
          gap: 6,
          flexWrap: "wrap",
          maxWidth: 1440,
        }}
      >
        <span
          style={{
            width: 8,
            height: 8,
            borderRadius: "50%",
            backgroundColor: "#FACC15",
            marginRight: 6,
          }}
        />
        {words.map((word, idx) => {
          const wordStart = delayFrames + idx * 1.6;
          const progress = interpolate(frame, [wordStart, wordStart + 5], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
          });
          const isAccent =
            accentWord && word.toLowerCase().includes(accentWord.toLowerCase());

          return (
            <span
              key={`${word}-${idx}`}
              style={{
                fontSize: 19,
                fontWeight: isAccent ? 700 : 500,
                letterSpacing: "-0.01em",
                color: isAccent ? "#FACC15" : "#FAFAF8",
                opacity: 0.35 + 0.65 * progress,
              }}
            >
              {word}
            </span>
          );
        })}
      </div>
    </div>
  );
};

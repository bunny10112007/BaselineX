import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";

export interface HeadlineWord {
  text: string;
  highlight?: "yellow" | "ink";
}

interface KineticHeadlineProps {
  words: HeadlineWord[];
  startFrame?: number;
  framesPerWord?: number;
  fontSize?: number;
  maxWidth?: number;
  showCursor?: boolean;
  align?: "center" | "left";
}

export const KineticHeadline: React.FC<KineticHeadlineProps> = ({
  words,
  startFrame = 0,
  framesPerWord = 5,
  fontSize = 64,
  maxWidth = 1280,
  showCursor = true,
  align = "center",
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const cursorBlink = Math.floor(frame / 10) % 2 === 0 ? 1 : 0.15;
  const lastWordFrame = startFrame + (words.length - 1) * framesPerWord;

  return (
    <div
      style={{
        display: "flex",
        flexWrap: "wrap",
        justifyContent: align === "center" ? "center" : "flex-start",
        alignItems: "center",
        gap: "12px 16px",
        maxWidth,
        lineHeight: 1.15,
      }}
    >
      {words.map((word, idx) => {
        const wordStart = startFrame + idx * framesPerWord;
        const local = Math.max(0, frame - wordStart);
        const revealed = frame >= wordStart;

        const pop = spring({
          frame: local,
          fps,
          config: { damping: 16, stiffness: 220, mass: 0.7 },
        });

        const y = interpolate(pop, [0, 1], [18, 0]);
        const isYellow = word.highlight === "yellow";
        const isInk = word.highlight === "ink";

        return (
          <span
            key={`${word.text}-${idx}`}
            style={{
              display: "inline-flex",
              alignItems: "center",
              fontSize,
              fontWeight: 800,
              letterSpacing: "-0.035em",
              opacity: revealed ? pop : 0,
              transform: `translateY(${y}px) scale(${interpolate(pop, [0, 1], [0.92, 1])})`,
              backgroundColor: isYellow
                ? "#FACC15"
                : isInk
                ? "#111318"
                : "transparent",
              color: isInk ? "#FAFAF8" : "#111318",
              padding: isYellow || isInk ? "4px 18px 6px 18px" : "0",
              borderRadius: isYellow || isInk ? 14 : 0,
              boxShadow: isYellow
                ? "0 6px 20px rgba(250, 204, 21, 0.28)"
                : isInk
                ? "0 8px 24px rgba(17, 19, 24, 0.18)"
                : "none",
            }}
          >
            {word.text}
          </span>
        );
      })}

      {showCursor && frame >= startFrame && (
        <span
          style={{
            display: "inline-block",
            width: 5,
            height: fontSize * 0.92,
            borderRadius: 3,
            backgroundColor: frame <= lastWordFrame + 40 ? "#111318" : "#6366F1",
            opacity: cursorBlink,
            marginLeft: 2,
          }}
        />
      )}
    </div>
  );
};

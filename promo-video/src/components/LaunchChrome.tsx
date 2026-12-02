import React from "react";
import { ShieldCheck } from "lucide-react";
import { useCurrentFrame, useVideoConfig } from "remotion";

export const LaunchChrome: React.FC = () => {
  const frame = useCurrentFrame();
  const { durationInFrames, fps } = useVideoConfig();

  const seconds = Math.min(45, Math.floor(frame / fps));
  const ss = String(seconds).padStart(2, "0");
  const progressPct = Math.min(100, (frame / (durationInFrames - 1)) * 100);

  return (
    <>
      <div
        style={{
          position: "absolute",
          top: 18,
          left: 44,
          right: 44,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          pointerEvents: "none",
          zIndex: 50,
        }}
      >
        <div
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 9,
            backgroundColor: "rgba(255, 255, 255, 0.88)",
            border: "1px solid rgba(17, 19, 24, 0.08)",
            boxShadow: "0 6px 20px rgba(17, 19, 24, 0.05)",
            borderRadius: 999,
            padding: "6px 14px",
          }}
        >
          <div
            style={{
              width: 22,
              height: 22,
              borderRadius: 6,
              backgroundColor: "#111318",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
            }}
          >
            <ShieldCheck size={13} color="#FACC15" />
          </div>
          <span style={{ fontSize: 14, fontWeight: 700, color: "#111318", letterSpacing: "-0.02em" }}>
            BaseLineX
          </span>
        </div>

        <div
          className="font-mono"
          style={{
            fontSize: 13,
            fontWeight: 600,
            color: "#111318",
            backgroundColor: "rgba(255, 255, 255, 0.88)",
            border: "1px solid rgba(17, 19, 24, 0.08)",
            boxShadow: "0 6px 20px rgba(17, 19, 24, 0.05)",
            borderRadius: 999,
            padding: "6px 14px",
            display: "inline-flex",
            alignItems: "center",
            gap: 8,
          }}
        >
          <span
            style={{
              width: 7,
              height: 7,
              borderRadius: "50%",
              backgroundColor: "#6366F1",
            }}
          />
          <span>00:{ss} / 00:45</span>
        </div>
      </div>

      {/* Bottom Progress Rail */}
      <div
        style={{
          position: "absolute",
          bottom: 0,
          left: 0,
          right: 0,
          height: 4,
          backgroundColor: "rgba(17, 19, 24, 0.07)",
          zIndex: 65,
        }}
      >
        <div
          style={{
            width: `${progressPct}%`,
            height: "100%",
            background: "linear-gradient(90deg, #111318 0%, #6366F1 55%, #FACC15 100%)",
          }}
        />
      </div>
    </>
  );
};

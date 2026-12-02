import React from "react";
import { AbsoluteFill, Audio, Sequence, staticFile } from "remotion";
import { LaunchChrome } from "./components/LaunchChrome";
import { LightBackground } from "./components/LightBackground";
import audioManifest from "./data/audioManifest.json";
import { Scene1Hook } from "./scenes/Scene1Hook";
import { Scene2SetupCard } from "./scenes/Scene2SetupCard";
import { Scene3ScanPipeline } from "./scenes/Scene3ScanPipeline";
import { Scene4SplitPaneZoom } from "./scenes/Scene4SplitPaneZoom";
import { Scene5ReviewStatus } from "./scenes/Scene5ReviewStatus";
import { Scene6Closing } from "./scenes/Scene6Closing";

interface AudioManifest {
  enabled: boolean;
  clips: Record<string, string>;
}

const manifest = audioManifest as AudioManifest;

export const BaseLineXPitch: React.FC = () => {
  const scenes = [
    { id: "scene1", from: 0, durationInFrames: 240, component: <Scene1Hook /> },
    { id: "scene2", from: 240, durationInFrames: 210, component: <Scene2SetupCard /> },
    { id: "scene3", from: 450, durationInFrames: 210, component: <Scene3ScanPipeline /> },
    { id: "scene4", from: 660, durationInFrames: 270, component: <Scene4SplitPaneZoom /> },
    { id: "scene5", from: 930, durationInFrames: 240, component: <Scene5ReviewStatus /> },
    { id: "scene6", from: 1170, durationInFrames: 180, component: <Scene6Closing /> },
  ];

  return (
    <AbsoluteFill style={{ backgroundColor: "#FAFAF8" }}>
      <LightBackground />
      <LaunchChrome />

      {scenes.map((scene) => (
        <Sequence
          key={scene.id}
          from={scene.from}
          durationInFrames={scene.durationInFrames}
          name={scene.id}
        >
          {scene.component}
          {manifest.enabled && manifest.clips[scene.id] && (
            <Audio src={staticFile(manifest.clips[scene.id])} />
          )}
        </Sequence>
      ))}
    </AbsoluteFill>
  );
};

import React from "react";
import { Composition } from "remotion";
import { BaseLineXPitch } from "./BaseLineXPitch";
import "./index.css";

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="BaseLineXPitch"
      component={BaseLineXPitch}
      durationInFrames={1350}
      fps={30}
      width={1920}
      height={1080}
    />
  );
};

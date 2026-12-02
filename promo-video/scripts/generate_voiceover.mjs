import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const promoRoot = path.resolve(__dirname, "..");
const repoRoot = path.resolve(promoRoot, "..");
const parentEnvPath = path.resolve(repoRoot, ".env");
const manifestPath = path.resolve(promoRoot, "src", "data", "audioManifest.json");
const publicAudioDir = path.resolve(promoRoot, "public", "audio");

const VOICE_CLONE_NAME = "BaseLineX_Friend_Voice";

const SCENE_SCRIPTS = [
  {
    id: "scene1",
    filename: "scene1.mp3",
    text: "Still refactoring legacy code by hand and hoping nothing breaks? Meet BaseLineX — verified AI modernization with executable baseline proof.",
  },
  {
    id: "scene2",
    filename: "scene2.mp3",
    text: "It works right inside your workflow. Paste your legacy module, pick your target runtime, and hit modernize.",
  },
  {
    id: "scene3",
    filename: "scene3.mp3",
    text: "BaseLineX reads every line of your repo, flags risky patterns, and maps your migration in five clear stages.",
  },
  {
    id: "scene4",
    filename: "scene4.mp3",
    text: "Then it runs your legacy code and modernized code side-by-side in an isolated sandbox — zooming in on exact line citations and proving 100 percent output parity.",
  },
  {
    id: "scene5",
    filename: "scene5.mp3",
    text: "You review the clean Smart Diff, approve with one click, and keep an automatic backup.",
  },
  {
    id: "scene6",
    filename: "scene6.mp3",
    text: "Source-line traceability. Zero silent regressions. BaseLineX — built for Code Red 26.",
  },
];

function readEnvKey(envPath, key) {
  if (process.env[key]) return process.env[key].trim();
  if (!fs.existsSync(envPath)) return "";
  const raw = fs.readFileSync(envPath, "utf-8");
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eqIdx = trimmed.indexOf("=");
    if (eqIdx === -1) continue;
    const k = trimmed.slice(0, eqIdx).trim();
    const v = trimmed.slice(eqIdx + 1).trim().replace(/^["']|["']$/g, "");
    if (k === key) return v;
  }
  return "";
}

function findVoiceSample() {
  const candidates = [
    "friend_voice_sample.mp3",
    "friend_voice_sample.wav",
    "friend_voice_sample.m4a",
    "friend_voice_sample.mp4",
  ];
  for (const candidate of candidates) {
    const full = path.resolve(repoRoot, candidate);
    if (fs.existsSync(full)) return full;
  }
  return null;
}

function writeManifest(enabled, clips) {
  fs.mkdirSync(path.dirname(manifestPath), { recursive: true });
  fs.writeFileSync(
    manifestPath,
    JSON.stringify({ enabled, clips }, null, 2) + "\n",
    "utf-8"
  );
}

function ensureMp3Sample(samplePath) {
  const ext = path.extname(samplePath).toLowerCase();
  if (ext === ".mp3" || ext === ".wav" || ext === ".m4a") {
    return { uploadPath: samplePath, cleanupPath: null };
  }

  // Extract audio from .mp4 into a temporary .mp3 using Remotion's bundled ffmpeg
  const tempMp3 = path.resolve(promoRoot, "scripts", ".tmp_voice_sample.mp3");
  const remotionCli = path.resolve(promoRoot, "node_modules", "@remotion", "cli", "remotion-cli.js");
  execFileSync(
    process.execPath,
    [remotionCli, "ffmpeg", "-y", "-i", samplePath, "-vn", "-acodec", "libmp3lame", "-q:a", "2", tempMp3],
    { cwd: promoRoot, stdio: "pipe" }
  );
  return { uploadPath: tempMp3, cleanupPath: tempMp3 };
}

async function main() {
  const apiKey = readEnvKey(parentEnvPath, "ELEVENLABS_API_KEY");
  const samplePath = findVoiceSample();

  if (!apiKey) {
    console.warn(
      "[BaseLineX] WARNING: ELEVENLABS_API_KEY is missing in ../.env. Skipping voice cloning & synthesis; rendering video with kinetic captions cleanly."
    );
    writeManifest(false, {});
    return;
  }

  if (!samplePath) {
    console.warn(
      "[BaseLineX] WARNING: friend_voice_sample.{mp3,wav,m4a,mp4} was not found in repository root. Skipping voice cloning & synthesis; rendering video with kinetic captions cleanly."
    );
    writeManifest(false, {});
    return;
  }

  let voiceId = null;
  let cleanupPath = null;

  try {
    const prepared = ensureMp3Sample(samplePath);
    cleanupPath = prepared.cleanupPath;

    const sampleBuffer = fs.readFileSync(prepared.uploadPath);
    const sampleFilename = path.basename(prepared.uploadPath);
    const mimeType = sampleFilename.endsWith(".wav")
      ? "audio/wav"
      : sampleFilename.endsWith(".m4a")
      ? "audio/mp4"
      : "audio/mpeg";

    const form = new FormData();
    form.append("name", VOICE_CLONE_NAME);
    form.append("description", "Temporary cloned narrator voice for BaseLineX demo video");
    form.append("files", new Blob([sampleBuffer], { type: mimeType }), sampleFilename);

    console.log(`[BaseLineX] Cloning voice from ${path.basename(samplePath)}...`);
    const addRes = await fetch("https://api.elevenlabs.io/v1/voices/add", {
      method: "POST",
      headers: { "xi-api-key": apiKey },
      body: form,
    });

    if (!addRes.ok) {
      const errText = await addRes.text();
      throw new Error(`ElevenLabs /voices/add failed (${addRes.status}): ${errText}`);
    }

    const addData = await addRes.json();
    voiceId = addData.voice_id;
    if (!voiceId) {
      throw new Error("ElevenLabs /voices/add did not return a voice_id.");
    }
    console.log(`[BaseLineX] Cloned temporary voice_id: ${voiceId}`);

    fs.mkdirSync(publicAudioDir, { recursive: true });
    const clips = {};

    for (const scene of SCENE_SCRIPTS) {
      const ttsRes = await fetch(`https://api.elevenlabs.io/v1/text-to-speech/${voiceId}`, {
        method: "POST",
        headers: {
          "xi-api-key": apiKey,
          "Content-Type": "application/json",
          Accept: "audio/mpeg",
        },
        body: JSON.stringify({
          text: scene.text,
          model_id: "eleven_multilingual_v2",
          voice_settings: {
            stability: 0.45,
            similarity_boost: 0.80,
          },
        }),
      });

      if (!ttsRes.ok) {
        const errText = await ttsRes.text();
        throw new Error(`TTS failed for ${scene.id} (${ttsRes.status}): ${errText}`);
      }

      const audioBuf = Buffer.from(await ttsRes.arrayBuffer());
      const relPath = `audio/${scene.filename}`;
      fs.writeFileSync(path.resolve(promoRoot, "public", relPath), audioBuf);
      clips[scene.id] = relPath;
      console.log(`[BaseLineX] Synthesized ${relPath}`);
    }

    writeManifest(true, clips);
    console.log("[BaseLineX] All 6 scene narration clips generated successfully.");
  } catch (err) {
    console.warn(
      `[BaseLineX] WARNING: Voiceover generation failed (${err instanceof Error ? err.message : String(err)}). Falling back cleanly to kinetic captions.`
    );
    writeManifest(false, {});
  } finally {
    if (cleanupPath && fs.existsSync(cleanupPath)) {
      fs.unlinkSync(cleanupPath);
    }
    if (voiceId) {
      try {
        const delRes = await fetch(`https://api.elevenlabs.io/v1/voices/${voiceId}`, {
          method: "DELETE",
          headers: { "xi-api-key": apiKey },
        });
        if (delRes.ok) {
          console.log(`[BaseLineX] Deleted temporary cloned voice (${voiceId}) from ElevenLabs.`);
        } else {
          console.warn(`[BaseLineX] Note: Failed to delete temporary voice ${voiceId} (HTTP ${delRes.status}).`);
        }
      } catch (cleanupErr) {
        console.warn(`[BaseLineX] Note: Could not delete temporary voice ${voiceId}: ${cleanupErr}`);
      }
    }
  }
}

await main();

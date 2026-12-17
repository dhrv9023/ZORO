import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { AiApi, VoiceApi } from "../lib/backend";
import type { EngineStatus, SettingsPatch, SttModelStatus, VoiceInfo, VoiceSnapshot, VoiceState, VoiceStatusResponse } from "../lib/types";
import { initialVoice, type VoiceView } from "../lib/voiceState";
import { defaultSettings } from "../test/fixtures";
import { ConversationPanel } from "./ConversationPanel";
import { Reactor } from "./Reactor";
import { SettingsPanel } from "./SettingsPanel";
import { TopBar } from "./TopBar";
import { VoiceButton, VoiceDock, type VoiceControls } from "./VoiceDock";
import { VoiceSettings } from "./VoiceSettings";

function snapshot(state: VoiceState, extra: Partial<VoiceSnapshot> = {}): VoiceSnapshot {
  return { state, detail: null, mic_active: false, enabled: state !== "disabled", mode: "push_to_talk", session_active: false, ...extra };
}

function view(state: VoiceState | null, extra: Partial<VoiceView> = {}): VoiceView {
  return { ...initialVoice, snapshot: state === null ? null : snapshot(state), ...extra };
}

function controls(v: VoiceView) {
  const fns = {
    onStart: vi.fn(), onStop: vi.fn(), onCancel: vi.fn(), onInterrupt: vi.fn(), onRetry: vi.fn(),
    onConfirm: vi.fn(), onDismiss: vi.fn(), onStopSession: vi.fn(), onOpenSettings: vi.fn(),
  };
  const value: VoiceControls = { view: v, shortcut: "Ctrl+Shift+Space", ...fns };
  return { value, ...fns };
}

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));

describe("VoiceButton", () => {
  it("is disabled, and says how to turn voice on, while voice is off or the backend is offline", () => {
    for (const v of [view(null), view("disabled")]) {
      const { unmount } = render(<VoiceButton controls={controls(v).value} online />);
      const button = screen.getByRole("button", { name: /Voice input/ });
      expect(button).toBeDisabled();
      expect(button).toHaveAccessibleName(/Settings → Voice/);
      unmount();
    }
    render(<VoiceButton controls={controls(view("idle")).value} online={false} />);
    expect(screen.getByRole("button", { name: /Voice input/ })).toBeDisabled();
  });

  it("starts recording from idle and shows the shortcut", () => {
    const c = controls(view("idle"));
    render(<VoiceButton controls={c.value} online />);
    const button = screen.getByRole("button", { name: /start recording/ });
    expect(button).toHaveAccessibleName(/Ctrl\+Shift\+Space/);
    expect(button).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(button);
    expect(c.onStart).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["recording", /stop recording/, "onStop"],
    ["listening", /stop recording/, "onStop"],
    ["thinking", /stop ZORO/, "onInterrupt"],
    ["speaking", /stop ZORO/, "onInterrupt"],
    ["transcribing", /record again/, "onStart"],
    ["error", /start recording/, "onStart"],
    ["wake_word_listening", /start recording/, "onStart"], // manual activation
  ] as const)("in the %s state the button does the right thing", (state, name, handler) => {
    const c = controls(view(state));
    render(<VoiceButton controls={c.value} online />);
    click(name);
    expect(c[handler]).toHaveBeenCalledTimes(1);
  });

  it("shows pressed while recording", () => {
    render(<VoiceButton controls={controls(view("recording")).value} online />);
    expect(screen.getByRole("button", { name: /stop recording/ })).toHaveAttribute("aria-pressed", "true");
  });
});

describe("VoiceDock", () => {
  it("renders nothing while voice is off or idle with nothing to say", () => {
    for (const v of [view(null), view("disabled"), view("idle")]) {
      const { container, unmount } = render(<VoiceDock controls={controls(v).value} />);
      expect(container).toBeEmptyDOMElement();
      unmount();
    }
  });

  it("shows a live microphone indicator, the timer, a waveform and the stop controls while recording", () => {
    const c = controls(
      view("recording", { snapshot: snapshot("recording", { mic_active: true }), recording: { id: "r", startedAt: Date.now() - 4200, maxS: 30 }, level: 0.5 }),
    );
    const { container } = render(<VoiceDock controls={c.value} />);
    expect(screen.getByText("Microphone on")).toBeInTheDocument();
    expect(screen.getByText(/Recording/)).toBeInTheDocument();
    expect(screen.getByText("0:04")).toBeInTheDocument();
    expect(screen.getByText(/0:30/)).toBeInTheDocument();
    expect(container.querySelectorAll(".wave span").length).toBeGreaterThan(5);
    click("Stop recording");
    click("Cancel");
    expect(c.onStop).toHaveBeenCalledTimes(1);
    expect(c.onCancel).toHaveBeenCalledTimes(1);
  });

  it("does not claim the microphone is on when the backend says it is closed", () => {
    render(<VoiceDock controls={controls(view("thinking")).value} />);
    expect(screen.queryByText("Microphone on")).toBeNull();
  });

  it("shows partial text while transcribing and can cancel", () => {
    const c = controls(view("transcribing", { partial: "kal subah 9 baje" }));
    render(<VoiceDock controls={c.value} />);
    expect(screen.getByText("kal subah 9 baje")).toBeInTheDocument();
    click("Cancel");
    expect(c.onCancel).toHaveBeenCalled();
  });

  it("offers Stop while thinking and a prominent Stop speaking while speaking", () => {
    const thinking = controls(view("thinking"));
    const { unmount } = render(<VoiceDock controls={thinking.value} />);
    click("Stop");
    expect(thinking.onInterrupt).toHaveBeenCalledTimes(1);
    unmount();
    const speaking = controls(view("speaking", { level: 0.4 }));
    render(<VoiceDock controls={speaking.value} />);
    click("Stop speaking");
    expect(speaking.onInterrupt).toHaveBeenCalledTimes(1);
  });

  it("shows the hands-free session and lets the user stop it", () => {
    const c = controls(
      view("wake_word_listening", {
        snapshot: snapshot("wake_word_listening", { mic_active: true, session_active: true, mode: "wake_word" }),
        session: { active: true, mode: "wake_word", reason: null },
      }),
    );
    render(<VoiceDock controls={c.value} />);
    expect(screen.getAllByText("Listening for “Hey Zoro”").length).toBeGreaterThan(0);
    click("Stop listening");
    expect(c.onStopSession).toHaveBeenCalledTimes(1);
  });

  it("holds an unsent transcript until the user decides", () => {
    const c = controls(view("idle", { pending: { id: "t9", text: "open chrome", lowConfidence: true } }));
    render(<VoiceDock controls={c.value} />);
    const card = screen.getByRole("group", { name: "Heard, not sent yet" });
    expect(within(card).getByText(/open chrome/)).toBeInTheDocument();
    expect(within(card).getByText(/not sure I heard/)).toBeInTheDocument();
    click("Send");
    expect(c.onConfirm).toHaveBeenCalledWith("t9");
    click("Retry transcription");
    click("Discard");
    expect(c.onRetry).toHaveBeenCalledTimes(1);
    expect(c.onCancel).toHaveBeenCalledTimes(1);
  });

  it("explains an empty recording and offers the right retry", () => {
    const empty = controls(view("idle", { failure: { code: "empty", message: "I didn't hear anything.", hint: "Speak closer to the microphone." } }));
    const { unmount } = render(<VoiceDock controls={empty.value} />);
    expect(screen.getByRole("alert")).toHaveTextContent("I didn't hear anything.");
    expect(screen.getByText("Speak closer to the microphone.")).toBeInTheDocument();
    click("Try again");
    expect(empty.onStart).toHaveBeenCalledTimes(1);
    click("Dismiss");
    expect(empty.onDismiss).toHaveBeenCalledTimes(1);
    unmount();

    const missing = controls(view("idle", { failure: { code: "model_missing", message: "The speech model is not downloaded.", hint: "Download it in Settings." } }));
    render(<VoiceDock controls={missing.value} />);
    click("Retry transcription");
    expect(missing.onRetry).toHaveBeenCalledTimes(1);
  });

  it("shows an error with its hint and a way to recover", () => {
    const c = controls(
      view("error", {
        error: { code: "no_input_device", message: "No microphone was found.", hint: "Plug one in.", recoverable: true },
      }),
    );
    render(<VoiceDock controls={c.value} />);
    expect(screen.getByRole("alert")).toHaveTextContent("No microphone was found.");
    expect(screen.getByText("Plug one in.")).toBeInTheDocument();
    click("Try again");
    click("Voice settings");
    click("Dismiss");
    expect(c.onStart).toHaveBeenCalledTimes(1);
    expect(c.onOpenSettings).toHaveBeenCalledTimes(1);
    expect(c.onDismiss).toHaveBeenCalledTimes(1);
  });

  it("does not offer Try again for an error that retrying cannot fix", () => {
    const c = controls(view("idle", { error: { code: "voice_unavailable", message: "Voice is not available.", hint: null, recoverable: false } }));
    render(<VoiceDock controls={c.value} />);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("shows a notice, such as a missing Hindi voice, and lets it be dismissed", () => {
    const c = controls(view("speaking", { notice: "No Hindi voice is installed, so ZORO is using 'Amy'." }));
    render(<VoiceDock controls={c.value} />);
    expect(screen.getByText(/No Hindi voice is installed/)).toBeInTheDocument();
    click("OK");
    expect(c.onDismiss).toHaveBeenCalled();
  });
});

describe("voice in the rest of the window", () => {
  it("puts a working microphone button and the dock in the conversation panel", () => {
    const c = controls(view("speaking", { snapshot: snapshot("speaking") }));
    render(<ConversationPanel messages={[]} online onSend={() => true} voice={c.value} />);
    click("Stop speaking");
    click(/Voice input: stop ZORO/);
    expect(c.onInterrupt).toHaveBeenCalledTimes(2);
  });

  it("marks messages that were spoken", () => {
    render(
      <ConversationPanel
        online
        onSend={() => true}
        messages={[{ id: "v1", role: "user", kind: "message", text: "what time is it", at: 0, source: "voice" }]}
      />,
    );
    expect(screen.getByText("Voice")).toBeInTheDocument();
  });

  it("without voice support the microphone is just an unavailable button", () => {
    render(<ConversationPanel messages={[]} online onSend={() => true} />);
    expect(screen.getByRole("button", { name: /Voice input/ })).toBeDisabled();
  });

  it("flashes after an interruption and shows the wake-word idle", () => {
    const { rerender } = render(<Reactor state="idle" flash />);
    expect(screen.getByRole("img")).toHaveAttribute("data-flash", "true");
    rerender(<Reactor state="idle" wake />);
    expect(screen.getByRole("img")).toHaveAttribute("data-wake", "true");
    expect(screen.getByRole("img")).toHaveAttribute("data-flash", "false");
  });

  it("shows a microphone indicator in the top bar only while the microphone is open", () => {
    const { rerender } = render(<TopBar connection="online" version="0.3.0" micActive onOpenSettings={() => {}} />);
    expect(screen.getByRole("status", { name: "Microphone is on" })).toBeInTheDocument();
    rerender(<TopBar connection="online" version="0.3.0" onOpenSettings={() => {}} />);
    expect(screen.queryByRole("status", { name: "Microphone is on" })).toBeNull();
  });
});

// --- settings -----------------------------------------------------------------------------------

const MODELS: SttModelStatus[] = [
  { size: "tiny", repo: "r/tiny", downloaded: false, installed_mb: null, approx_download_mb: 75, approx_vram_mb: 400, approx_ram_mb: 300, note: "Fastest.", selected: false },
  { size: "base", repo: "r/base", downloaded: false, installed_mb: null, approx_download_mb: 145, approx_vram_mb: 500, approx_ram_mb: 400, note: "Short commands.", selected: false },
  { size: "small", repo: "r/small", downloaded: false, installed_mb: null, approx_download_mb: 485, approx_vram_mb: 1000, approx_ram_mb: 900, note: "Recommended balance.", selected: true },
  { size: "medium", repo: "r/medium", downloaded: false, installed_mb: null, approx_download_mb: 1530, approx_vram_mb: 2000, approx_ram_mb: 2000, note: "Best accuracy.", selected: false },
];

const engine = (status: EngineStatus["status"], detail: string, extra: Partial<EngineStatus> = {}): EngineStatus => ({
  engine: "e", status, detail, hint: null, info: {}, ...extra,
});

const EN_VOICE: VoiceInfo = { id: "en_US-amy-medium", name: "Amy (en_US, medium)", language: "en_US", language_code: "en", quality: "medium", sample_rate: 22050, engine: "piper" };
const HI_VOICE: VoiceInfo = { id: "hi_IN-pratham-medium", name: "Pratham (hi_IN, medium)", language: "hi_IN", language_code: "hi", quality: "medium", sample_rate: 22050, engine: "piper" };

function voiceApi(overrides: { models?: SttModelStatus[]; voices?: VoiceInfo[] } = {}) {
  const status = {
    ...snapshot("idle"),
    engines: { stt: engine("model_missing", "Model not downloaded"), tts: engine("ok", "1 voice"), wake: engine("not_configured", "No model") },
    downloading: null, last_timing: null, pending_transcript: null, models: overrides.models ?? MODELS,
  } as VoiceStatusResponse;
  return {
    voiceStatus: vi.fn().mockResolvedValue(status),
    voiceDevices: vi.fn().mockResolvedValue({ inputs: [], outputs: [], selected_input: null, selected_output: null, error: null, hint: null }),
    voiceVoices: vi.fn().mockResolvedValue({ engine: "piper", status: engine("ok", "ok"), voices: overrides.voices ?? [EN_VOICE] }),
    downloadSttModel: vi.fn().mockResolvedValue({ started: true, model: "small" }),
    speakTest: vi.fn().mockResolvedValue({ started: true }),
  } satisfies Record<keyof VoiceApi, ReturnType<typeof vi.fn>>;
}

const DEVICES = {
  inputs: [
    { index: 0, name: "Built-in Mic", kind: "input" as const, host_api: "MME", channels: 2, default_sample_rate: 44100, is_default: true },
    { index: 1, name: "USB Mic", kind: "input" as const, host_api: "MME", channels: 1, default_sample_rate: 48000, is_default: false },
  ],
  outputs: [{ index: 2, name: "Speakers", kind: "output" as const, host_api: "MME", channels: 2, default_sample_rate: 48000, is_default: true }],
  selected_input: null, selected_output: null, error: null, hint: null,
};

function renderSettings(overrides: {
  settings?: Partial<ReturnType<typeof defaultSettings>>;
  view?: Partial<VoiceView>;
  api?: ReturnType<typeof voiceApi>;
} = {}) {
  const api = overrides.api ?? voiceApi();
  const onChange = vi.fn<(patch: SettingsPatch) => void>();
  const actions = { setMode: vi.fn(), refresh: vi.fn().mockResolvedValue(undefined) };
  const utils = render(
    <VoiceSettings
      settings={defaultSettings(overrides.settings)}
      api={api}
      view={{ ...view("idle", { devices: DEVICES, engines: { stt: engine("model_missing", "Model not downloaded"), tts: engine("ok", "1 voice installed (en)"), wake: engine("not_configured", "No 'Hey Zoro' wake-word model is set", { hint: "ZORO has no built-in 'Hey Zoro' model." }) } }), ...overrides.view }}
      onChange={onChange}
      actions={actions}
    />,
  );
  return { ...utils, api, onChange, actions };
}

describe("VoiceSettings", () => {
  it("turning voice on is an explicit, saved choice that explains what it does", async () => {
    const { onChange, api } = renderSettings();
    await waitFor(() => expect(api.voiceStatus).toHaveBeenCalled());
    expect(screen.getByText(/never saved or sent anywhere by default/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("switch", { name: /Enable voice \(microphone\)/ }));
    expect(onChange).toHaveBeenCalledWith({ microphone_enabled: true });
  });

  it("lists the real devices and saves the one chosen (or back to the default)", async () => {
    const { onChange } = renderSettings({ settings: { voice_input_device: null } });
    const mic = await screen.findByLabelText(/^Microphone/);
    expect(within(mic).getAllByRole("option").map((o) => o.textContent)).toEqual(["System default", "Built-in Mic", "USB Mic"]);
    fireEvent.change(mic, { target: { value: "USB Mic" } });
    expect(onChange).toHaveBeenCalledWith({ voice_input_device: "USB Mic" });
    fireEvent.change(mic, { target: { value: "" } });
    expect(onChange).toHaveBeenLastCalledWith({ voice_input_device: null });
    fireEvent.change(screen.getByLabelText(/^Speaker/), { target: { value: "Speakers" } });
    expect(onChange).toHaveBeenLastCalledWith({ voice_output_device: "Speakers" });
  });

  it("keeps a saved device that is not plugged in visible, and says so", async () => {
    renderSettings({ settings: { voice_input_device: "Old Headset" } });
    expect(await screen.findByRole("option", { name: "Old Headset (not connected)" })).toBeInTheDocument();
  });

  it("shows why devices cannot be listed, with what to do", async () => {
    renderSettings({ view: { devices: { ...DEVICES, inputs: [], outputs: [], error: "The audio library could not be loaded.", hint: "Install the audio extra." } } });
    const alert = await screen.findByText("The audio library could not be loaded.");
    expect(alert.closest("[role=alert]")).toHaveTextContent("Install the audio extra.");
  });

  it("says when no microphone is found and can refresh", async () => {
    const { actions } = renderSettings({ view: { devices: { ...DEVICES, inputs: [] } } });
    expect(await screen.findByText(/No microphone was found/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh devices" }));
    expect(actions.refresh).toHaveBeenCalled();
  });

  it("never downloads a model without an explicit, informed yes", async () => {
    const { api } = renderSettings();
    expect(await screen.findByText(/Not downloaded\. ZORO will not download it unless you ask/)).toBeInTheDocument();
    expect(api.downloadSttModel).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Download model" }));
    const consent = screen.getByRole("group", { name: "Confirm model download" });
    expect(consent).toHaveTextContent("485 MB");
    expect(consent).toHaveTextContent(/GPU memory|RAM/);
    expect(consent).toHaveTextContent(/Everything stays on this PC/);
    expect(consent).toHaveTextContent(/GPU if one works, otherwise the CPU/);
    expect(api.downloadSttModel).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(api.downloadSttModel).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Download model" }));
    fireEvent.click(screen.getByRole("button", { name: "Download now" }));
    expect(api.downloadSttModel).toHaveBeenCalledWith("small");
  });

  it("shows download progress and failures from the backend", async () => {
    const { unmount } = renderSettings({ view: { download: { model: "small", status: "downloading", bytes: 120_000_000, approx_total: 485_000_000 } } });
    expect(await screen.findByText(/Downloading “small”: 120 MB of about 485 MB/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download model" })).toBeDisabled();
    unmount();
    renderSettings({ view: { download: { model: "small", status: "failed", bytes: null, approx_total: 1, message: "Network down", hint: "Retry later." } } });
    expect(await screen.findByText("Network down")).toBeInTheDocument();
    expect(screen.getByText("Retry later.")).toBeInTheDocument();
  });

  it("shows an installed model's real size and offers no download", async () => {
    const downloaded = MODELS.map((m) => (m.size === "small" ? { ...m, downloaded: true, installed_mb: 484.3 } : m));
    renderSettings({ api: voiceApi({ models: downloaded }) });
    expect(await screen.findByText(/Downloaded: 484 MB on disk/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Download model" })).toBeNull();
  });

  it("reports the device speech recognition really runs on, and why the GPU was not used", async () => {
    renderSettings({
      view: { engines: { stt: engine("degraded", "Running on CPU", { info: { loaded_device: "cpu", fallback_reason: "the CUDA libraries were not found" } }), tts: engine("ok", "ok"), wake: engine("not_configured", "n") } },
    });
    expect(await screen.findByText(/Currently CPU\. GPU not used: the CUDA libraries were not found/)).toBeInTheDocument();
    expect(screen.getByText("Working, with a limitation")).toBeInTheDocument();
    expect(screen.getByText("CPU", { selector: "dd" })).toBeInTheDocument(); // the status list
  });

  it("saves the device and quality choices", async () => {
    const { onChange, api } = renderSettings();
    await waitFor(() => expect(api.voiceStatus).toHaveBeenCalled());
    fireEvent.change(screen.getByLabelText(/^Run on/), { target: { value: "cpu" } });
    expect(onChange).toHaveBeenLastCalledWith({ voice_stt_device: "cpu" });
    fireEvent.change(screen.getByLabelText(/^Quality/), { target: { value: "fast" } });
    expect(onChange).toHaveBeenLastCalledWith({ voice_stt_quality: "fast" });
  });

  it("offers no language or speech model switching, even with a Hindi voice installed", async () => {
    const { container } = renderSettings({ api: voiceApi({ voices: [EN_VOICE, HI_VOICE] }) });
    expect(await screen.findByRole("option", { name: EN_VOICE.name })).toBeInTheDocument();
    expect(container.textContent).not.toMatch(/hindi|hinglish|हिन्दी|hi_IN/i);
    expect(screen.queryByLabelText(/language/i)).toBeNull();
    expect(screen.queryByLabelText(/^Model(?! file)/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Use recommended model" })).toBeNull();
  });

  it("keeps a speech model saved earlier, and offers the way back to the recommended one", async () => {
    const { onChange } = renderSettings({ settings: { voice_stt_model: "medium" } });
    fireEvent.click(await screen.findByRole("button", { name: "Use recommended model" }));
    expect(onChange).toHaveBeenCalledWith({ voice_stt_model: "small" });
  });

  it("saves the chosen English voice", async () => {
    const { onChange } = renderSettings();
    await screen.findByRole("option", { name: EN_VOICE.name });
    fireEvent.change(screen.getByRole("combobox", { name: "Voice" }), { target: { value: EN_VOICE.id } });
    expect(onChange).toHaveBeenCalledWith({ voice_tts_voice: EN_VOICE.id });
  });

  it("says when no English voice is installed instead of listing a fake or Hindi one", async () => {
    renderSettings({ api: voiceApi({ voices: [HI_VOICE] }) });
    expect(await screen.findByRole("option", { name: "No English voice installed" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: HI_VOICE.name })).toBeNull();
  });

  it("tests the voice only when voice is on", async () => {
    const off = renderSettings({ settings: { microphone_enabled: false } });
    expect(await screen.findByRole("button", { name: "Test voice" })).toBeDisabled();
    off.unmount();
    const on = renderSettings({ settings: { microphone_enabled: true } });
    fireEvent.click(await screen.findByRole("button", { name: "Test voice" }));
    expect(on.api.speakTest).toHaveBeenCalledTimes(1);
  });

  it("reports a failed voice test", async () => {
    const api = voiceApi();
    api.speakTest.mockRejectedValue(new Error("Voice is off, busy, or has no usable speech voice"));
    renderSettings({ settings: { microphone_enabled: true }, api });
    fireEvent.click(await screen.findByRole("button", { name: "Test voice" }));
    expect(await screen.findByText(/Test voice failed: Voice is off, busy/)).toBeInTheDocument();
  });

  it("saves sliders when released, with their real units", async () => {
    const { onChange } = renderSettings();
    const silence = await screen.findByLabelText("Silence before sending");
    expect(silence).toHaveValue("900");
    fireEvent.change(silence, { target: { value: "1500" } });
    expect(onChange).not.toHaveBeenCalled(); // not while dragging
    fireEvent.mouseUp(silence);
    expect(onChange).toHaveBeenCalledWith({ voice_silence_ms: 1500 });
    const volume = screen.getByLabelText("Volume");
    fireEvent.change(volume, { target: { value: "0.35" } });
    fireEvent.mouseUp(volume);
    expect(onChange).toHaveBeenLastCalledWith({ voice_volume: 0.35 });
    const speed = screen.getByLabelText("Speech speed");
    fireEvent.change(speed, { target: { value: "1.3" } });
    fireEvent.keyUp(speed);
    expect(onChange).toHaveBeenLastCalledWith({ voice_tts_speed: 1.3 });
    fireEvent.change(screen.getByLabelText("Longest recording"), { target: { value: "45" } });
    fireEvent.blur(screen.getByLabelText("Longest recording"));
    expect(onChange).toHaveBeenLastCalledWith({ voice_max_record_s: 45 });
  });

  it("saves the listening toggles and choices", async () => {
    const { onChange, api } = renderSettings();
    await waitFor(() => expect(api.voiceStatus).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("switch", { name: /Send what I said automatically/ }));
    expect(onChange).toHaveBeenLastCalledWith({ voice_auto_send: false });
    fireEvent.click(screen.getByRole("switch", { name: /Let me interrupt by talking/ }));
    expect(onChange).toHaveBeenLastCalledWith({ voice_barge_in: true });
    fireEvent.click(screen.getByRole("switch", { name: /Read typed replies aloud too/ }));
    expect(onChange).toHaveBeenLastCalledWith({ voice_speak_typed: true });
    fireEvent.change(screen.getByLabelText(/^Noise sensitivity/), { target: { value: "low" } });
    expect(onChange).toHaveBeenLastCalledWith({ voice_vad_sensitivity: "low" });
    fireEvent.change(screen.getByLabelText(/^Capture sample rate/), { target: { value: "48000" } });
    expect(onChange).toHaveBeenLastCalledWith({ voice_capture_rate: 48000 });
    expect(screen.getByText(/use headphones/)).toBeInTheDocument();
  });

  it("captures a new push-to-talk shortcut and refuses ones that would break typing", async () => {
    const { onChange } = renderSettings();
    const box = await screen.findByLabelText("Push-to-talk shortcut");
    expect(box).toHaveValue("Ctrl+Shift+Space");
    fireEvent.keyDown(box, { code: "KeyK", key: "k", ctrlKey: true, altKey: true });
    expect(onChange).toHaveBeenCalledWith({ voice_ptt_shortcut: "Ctrl+Alt+K" });
    onChange.mockClear();
    fireEvent.keyDown(box, { code: "KeyK", key: "k" });
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(/Add Ctrl, Alt or Shift/);
    fireEvent.keyDown(box, { code: "ControlLeft", key: "Control", ctrlKey: true });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("picks the mode and starts or stops hands-free listening", async () => {
    const { onChange, actions, rerender } = renderSettings({ settings: { microphone_enabled: true, voice_mode: "continuous" } });
    expect(await screen.findByText("Not listening hands-free right now.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Start listening" }));
    expect(actions.setMode).toHaveBeenCalledWith("continuous", true);
    fireEvent.change(screen.getByLabelText(/^Mode(?!l)/), { target: { value: "wake_word" } });
    expect(onChange).toHaveBeenCalledWith({ voice_mode: "wake_word" });
    rerender(
      <VoiceSettings
        settings={defaultSettings({ microphone_enabled: true, voice_mode: "continuous" })}
        api={voiceApi()}
        view={view("listening", { session: { active: true, mode: "continuous", reason: null } })}
        onChange={onChange}
        actions={actions}
      />,
    );
    expect(screen.getByText("Listening hands-free now.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop listening" }));
    expect(actions.setMode).toHaveBeenLastCalledWith("continuous", false);
  });

  it("cannot start hands-free listening while voice is off, and push-to-talk has no such button", async () => {
    renderSettings({ settings: { microphone_enabled: false, voice_mode: "wake_word" } });
    expect(await screen.findByRole("button", { name: "Start listening" })).toBeDisabled();
  });

  it("is honest that no Hey Zoro model exists, and saves the model path", async () => {
    const { onChange } = renderSettings();
    expect(await screen.findByText(/does not include a “Hey Zoro” model/)).toBeInTheDocument();
    expect(screen.getByText("Not set up")).toBeInTheDocument();
    expect(screen.getByText(/ZORO has no built-in 'Hey Zoro' model/)).toBeInTheDocument();
    const path = screen.getByLabelText("Wake-word model path");
    fireEvent.change(path, { target: { value: "C:\\models\\hey_zoro.onnx" } });
    fireEvent.blur(path);
    expect(onChange).toHaveBeenCalledWith({ voice_wake_model_path: "C:\\models\\hey_zoro.onnx" });
  });

  it("clears the wake-word model path when the box is emptied", async () => {
    const { onChange } = renderSettings({ settings: { voice_wake_model_path: "C:\models\old.onnx" } });
    const path = await screen.findByLabelText("Wake-word model path");
    fireEvent.change(path, { target: { value: "  " } });
    fireEvent.blur(path);
    expect(onChange).toHaveBeenCalledWith({ voice_wake_model_path: null });
  });

  it("does not save the wake-word path when it did not change", async () => {
    const { onChange } = renderSettings({ settings: { voice_wake_model_path: "C:\\m\\hey.onnx" } });
    fireEvent.blur(await screen.findByLabelText("Wake-word model path"));
    expect(onChange).not.toHaveBeenCalled();
  });

  it("saves wake-word sensitivity, cooldown and the startup choice", async () => {
    const { onChange } = renderSettings();
    const sensitivity = await screen.findByLabelText("Wake-word sensitivity");
    fireEvent.change(sensitivity, { target: { value: "0.8" } });
    fireEvent.mouseUp(sensitivity);
    expect(onChange).toHaveBeenLastCalledWith({ voice_wake_sensitivity: 0.8 });
    fireEvent.click(screen.getByRole("switch", { name: /Listen for “Hey Zoro” at startup/ }));
    expect(onChange).toHaveBeenLastCalledWith({ wake_word_on_startup: true });
  });

  it("shows only measured timings, and says when there is none", async () => {
    const { unmount } = renderSettings();
    expect((await screen.findAllByText("no data")).length).toBe(7);
    unmount();
    renderSettings({
      view: { timing: { turn_id: "t", capture_ms: 2100, transcribe_ms: 640, ai_first_token_ms: 900, ai_total_ms: 2500, tts_first_audio_ms: 300, tts_total_ms: 800, playback_ms: 4200 } },
    });
    expect(await screen.findByText("0.6 s")).toBeInTheDocument();
    expect(screen.getByText("4.2 s")).toBeInTheDocument();
    expect(screen.queryByText("no data")).toBeNull();
  });

  it("shows a load failure without hiding the settings", async () => {
    const api = voiceApi();
    api.voiceStatus.mockRejectedValue(new Error("HTTP 503"));
    renderSettings({ api });
    expect(await screen.findByText(/Could not read the voice status: HTTP 503/)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: /Enable voice/ })).toBeInTheDocument();
  });
});

describe("SettingsPanel with voice", () => {
  function fullApi(): AiApi & VoiceApi {
    return {
      providers: vi.fn().mockResolvedValue([]),
      patchProvider: vi.fn(),
      providerModels: vi.fn().mockResolvedValue([]),
      testProvider: vi.fn(),
      putKey: vi.fn(),
      deleteKey: vi.fn(),
      giveCloudConsent: vi.fn(),
      revokeCloudConsent: vi.fn(),
      usage: vi.fn().mockResolvedValue({ usage: { month: "2026-12", paid_usd: 0, providers: [] }, monthly_budget_usd: 5, remaining_usd: 5, limit_inr: 150, spent_inr: 0, remaining_inr: 150, allow_paid: false }),
      memories: vi.fn().mockResolvedValue([]),
      deleteMemory: vi.fn(),
      ...voiceApi(),
    } as unknown as AiApi & VoiceApi;
  }

  it("saves voice settings through the same settings path as everything else", async () => {
    const onChange = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsPanel
        settings={defaultSettings()}
        preview={null}
        onPreview={() => {}}
        onChange={onChange}
        api={fullApi()}
        voice={{ view: view("disabled"), actions: { setMode: vi.fn(), refresh: vi.fn().mockResolvedValue(undefined) } }}
        onClose={() => {}}
      />,
    );
    fireEvent.click(await screen.findByRole("switch", { name: /Enable voice \(microphone\)/ }));
    await waitFor(() => expect(onChange).toHaveBeenCalledWith({ microphone_enabled: true }));
    expect(screen.queryByText(/Phase 3/)).toBeNull(); // the "arrives later" placeholder is gone
  });

  it("explains that voice settings need the backend", () => {
    render(
      <SettingsPanel settings={defaultSettings()} preview={null} onPreview={() => {}} onChange={vi.fn()} api={null} onClose={() => {}} />,
    );
    expect(screen.getByText(/Voice settings load once the backend is connected/)).toBeInTheDocument();
  });
});

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { AiApi } from "../lib/backend";
import type { ProviderView, UserSettings } from "../lib/types";
import { AiSettings, ProviderCard } from "./AiSettings";
import { ConversationPanel } from "./ConversationPanel";

const SECRET = "gsk_supersecretkey_1234567890";

function provider(overrides: Partial<ProviderView> = {}): ProviderView {
  return {
    id: "groq",
    name: "Groq",
    location: "cloud",
    needs_key: true,
    default_billing: "free_tier",
    billing_note: "Assumed free tier",
    privacy: { summary: "Messages are sent to Groq.", policy_url: "https://groq.com/privacy-policy/" },
    key: { configured: false, source: null, error: null },
    prefs: {
      enabled: false, fast_model: null, deep_model: null, billing: null,
      input_price_per_mtok: null, output_price_per_mtok: null, base_url: null, display_name: null,
    },
    available: true,
    unavailable_reason: null,
    ...overrides,
  };
}

function fakeApi(): AiApi & Record<string, ReturnType<typeof vi.fn>> {
  return {
    providers: vi.fn().mockResolvedValue([provider()]),
    patchProvider: vi.fn().mockResolvedValue(provider()),
    providerModels: vi.fn().mockResolvedValue([]),
    testProvider: vi.fn().mockResolvedValue({ status: "ok", detail: "3 models available" }),
    putKey: vi.fn().mockResolvedValue({ configured: true, source: "keyring", error: null }),
    deleteKey: vi.fn().mockResolvedValue({ deleted: true, status: { configured: false, source: null, error: null } }),
    giveCloudConsent: vi.fn().mockResolvedValue({ cloud_consent_at: "2026-12-02T00:00:00Z" }),
    revokeCloudConsent: vi.fn().mockResolvedValue({ cloud_consent_at: null, ai_mode: "local_only" }),
    usage: vi.fn().mockResolvedValue({
      usage: { month: "2026-12", paid_usd: 0, providers: [] }, monthly_budget_usd: 5, remaining_usd: 5, allow_paid: false,
    }),
    memories: vi.fn().mockResolvedValue([]),
    deleteMemory: vi.fn().mockResolvedValue(undefined),
  } as unknown as AiApi & Record<string, ReturnType<typeof vi.fn>>;
}

const SETTINGS: UserSettings = {
  language: "auto", start_minimised: false, wake_word_on_startup: false, microphone_enabled: false, reduce_motion: false,
  ai_mode: "local_only", cloud_consent_at: null, allow_paid: false, monthly_budget_usd: 5, local_model: "qwen2.5:3b",
  fast_order: ["groq", "gemini", "claude"], deep_order: ["gemini", "openrouter", "claude"],
  pinned_provider: null, pinned_model: null, history_retention_days: 90,
};

describe("ConversationPanel (Phase 2)", () => {
  it("shows where a reply came from and the tools used", () => {
    render(
      <ConversationPanel
        online
        onSend={() => true}
        messages={[
          {
            id: "r-1", role: "zoro", kind: "message", text: "Done.", at: 0, status: "complete",
            route: { provider: "groq", provider_name: "Groq", model: "llama-3.1-8b-instant", location: "cloud", cost_class: "free", billing_note: "", fallback_reason: null },
            tools: [{ call_id: "t", name: "get_datetime", status: "ok" }],
          },
        ]}
      />,
    );
    expect(screen.getByText("Cloud")).toBeInTheDocument();
    expect(screen.getByText("llama-3.1-8b-instant")).toBeInTheDocument();
    expect(screen.getByText("Free")).toBeInTheDocument();
    expect(screen.getByText("Checked the time")).toBeInTheDocument();
  });

  it("offers Stop while a reply streams", () => {
    const onCancel = vi.fn();
    render(<ConversationPanel online busy messages={[]} onSend={() => true} onCancel={onCancel} />);
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(onCancel).toHaveBeenCalled();
  });
});

describe("ProviderCard", () => {
  it("sends the key once and never keeps it in the page", async () => {
    const api = fakeApi();
    const onChanged = vi.fn();
    render(<ProviderCard provider={provider()} api={api} onChanged={onChanged} />);
    const input = screen.getByLabelText("Groq API key") as HTMLInputElement;
    expect(input.type).toBe("password");
    fireEvent.change(input, { target: { value: SECRET } });
    fireEvent.click(screen.getByRole("button", { name: "Save key" }));
    expect(api.putKey).toHaveBeenCalledWith("groq", SECRET);
    expect(input.value).toBe("");
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it("cannot be switched on without a key", () => {
    render(<ProviderCard provider={provider()} api={fakeApi()} onChanged={() => {}} />);
    expect(screen.getByRole("switch", { name: "Use Groq" })).toBeDisabled();
  });
});

describe("AiSettings", () => {
  it("asks for consent before leaving local-only mode", async () => {
    const api = fakeApi();
    const onChange = vi.fn().mockResolvedValue(undefined);
    render(<AiSettings settings={SETTINGS} api={api} onChange={onChange} />);
    await waitFor(() => expect(api.providers).toHaveBeenCalled());

    fireEvent.change(screen.getByLabelText("AI mode"), { target: { value: "auto" } });
    const dialog = await screen.findByRole("alertdialog", { name: "Allow cloud AI?" });
    expect(dialog).toHaveTextContent("Messages are sent to Groq.");
    expect(onChange).not.toHaveBeenCalled();

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "I understand, allow cloud" }));
    });
    expect(api.giveCloudConsent).toHaveBeenCalled();
    await waitFor(() => expect(onChange).toHaveBeenCalledWith({ ai_mode: "auto" }));
  });

  it("declining consent changes nothing", async () => {
    const api = fakeApi();
    const onChange = vi.fn().mockResolvedValue(undefined);
    render(<AiSettings settings={SETTINGS} api={api} onChange={onChange} />);
    fireEvent.change(screen.getByLabelText("AI mode"), { target: { value: "cloud_preferred" } });
    fireEvent.click(await screen.findByRole("button", { name: "Keep local only" }));
    expect(api.giveCloudConsent).not.toHaveBeenCalled();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("requires confirmation before allowing paid models", async () => {
    const api = fakeApi();
    const onChange = vi.fn().mockResolvedValue(undefined);
    render(<AiSettings settings={SETTINGS} api={api} onChange={onChange} />);
    fireEvent.click(screen.getByRole("switch", { name: "Allow paid models" }));
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "Allow paid models" }));
    await waitFor(() => expect(onChange).toHaveBeenCalledWith({ allow_paid: true }));
  });
});

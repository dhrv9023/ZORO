import { useCallback, useEffect, useRef, useState } from "react";

import type { AiApi } from "../lib/backend";
import { formatInr, formatUsd } from "../lib/format";
import type {
  AiMode,
  CloudProviderId,
  Memory,
  ModelView,
  ProviderPrefs,
  ProviderView,
  SettingsPatch,
  UsageView,
  UserSettings,
} from "../lib/types";

const MODES: { value: AiMode; label: string; hint: string }[] = [
  { value: "local_only", label: "Local only", hint: "Everything stays on this PC (Ollama). Nothing is sent online." },
  { value: "hybrid", label: "Hybrid", hint: "Answers on this PC. Only demanding questions with nothing private in them go to Google Gemini, within your monthly limit." },
  { value: "auto", label: "Automatic", hint: "Quick questions run locally; longer or harder ones may use the cloud providers you switch on." },
  { value: "cloud_preferred", label: "Cloud first", hint: "Uses the cloud providers you switch on, falling back to the local model." },
  { value: "pinned", label: "Pinned", hint: "Always uses the one provider you pick, falling back to the local model." },
];

const COST_LABEL: Record<string, string> = { free: "free", paid: "paid", unknown: "price unknown" };

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

// --- consent -----------------------------------------------------------------------------

interface ConsentModalProps {
  providers: ProviderView[];
  onAccept(): void;
  onCancel(): void;
}

export function ConsentModal({ providers, onAccept, onCancel }: ConsentModalProps) {
  const cloud = providers.filter((p) => p.location === "cloud");
  return (
    <div className="modal-backdrop">
      <div className="modal" role="alertdialog" aria-modal="true" aria-labelledby="consent-title">
        <h3 id="consent-title">Allow cloud AI?</h3>
        <p>
          When a cloud provider answers, the message you just typed is sent to that company over the internet. Earlier
          messages, saved memories and details of this PC are not, and a message that looks private stays here, though
          that check can miss things. Local-only mode never sends anything.
        </p>
        <p>Only providers you switch on below are ever used, and paid models stay off unless you allow them.</p>
        <ul className="privacy-list">
          {cloud.map((p) => (
            <li key={p.id}>
              <strong>{p.name}:</strong> {p.privacy.summary}
              {p.privacy.policy_url ? <span className="policy-url">Policy: {p.privacy.policy_url}</span> : null}
            </li>
          ))}
        </ul>
        <div className="modal-actions">
          <button type="button" className="chip" onClick={onCancel}>
            Keep local only
          </button>
          <button type="button" className="send-button" onClick={onAccept}>
            I understand, allow cloud
          </button>
        </div>
      </div>
    </div>
  );
}

// --- provider card -----------------------------------------------------------------------

interface ProviderCardProps {
  provider: ProviderView;
  api: AiApi;
  onChanged(): void;
}

export function ProviderCard({ provider, api, onChanged }: ProviderCardProps) {
  // The key input is deliberately uncontrolled: the key never enters React state.
  const keyInput = useRef<HTMLInputElement>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [models, setModels] = useState<ModelView[] | null>(null);
  const prefs = provider.prefs;
  const id = provider.id as CloudProviderId;
  const hasKey = provider.key?.configured ?? false;
  const ready = (provider.needs_key ? hasKey : true) && (id !== "custom" || Boolean(prefs.base_url));

  const run = (action: Promise<unknown>, done?: string) => {
    setMessage(null);
    action
      .then(() => {
        if (done) setMessage(done);
        onChanged();
      })
      .catch((e: unknown) => setMessage(errorText(e)));
  };

  const saveKey = () => {
    const input = keyInput.current;
    if (!input || !input.value.trim()) return;
    const value = input.value;
    input.value = "";
    run(api.putKey(id, value), "Key saved to Windows Credential Manager");
  };

  const patch = (change: Partial<ProviderPrefs>) => run(api.patchProvider(id, change));

  const loadModels = () => {
    setMessage(null);
    api
      .providerModels(id, true)
      .then(setModels)
      .catch((e: unknown) => setMessage(errorText(e)));
  };

  const test = () => {
    setMessage("Testing…");
    api
      .testProvider(id)
      .then((r) => setMessage(r.status === "ok" ? `Connected: ${r.detail}` : `${r.status}: ${r.detail}`))
      .catch((e: unknown) => setMessage(errorText(e)));
  };

  const priceInput = (field: "input_price_per_mtok" | "output_price_per_mtok", label: string) => (
    <label className="setting-row">
      <span className="setting-label">{label}</span>
      <input
        type="number"
        min={0}
        max={1000}
        step="0.01"
        defaultValue={prefs[field] ?? ""}
        aria-label={`${provider.name} ${label}`}
        onBlur={(e) => {
          const change: Partial<ProviderPrefs> = {};
          change[field] = e.target.value === "" ? null : Number(e.target.value);
          patch(change);
        }}
      />
    </label>
  );

  const modelSelect = (tier: "fast_model" | "deep_model", label: string) => (
    <label className="setting-row">
      <span className="setting-label">{label}</span>
      <select
        value={prefs[tier] ?? ""}
        aria-label={`${provider.name} ${label}`}
        onChange={(e) => {
          const change: Partial<ProviderPrefs> = {};
          change[tier] = e.target.value || null;
          patch(change);
        }}
      >
        <option value="">Automatic</option>
        {prefs[tier] && !models?.some((m) => m.id === prefs[tier]) ? <option value={prefs[tier]!}>{prefs[tier]}</option> : null}
        {(models ?? []).map((m) => (
          <option key={m.id} value={m.id}>
            {m.id} ({COST_LABEL[m.cost_class]})
          </option>
        ))}
      </select>
    </label>
  );

  return (
    <article className="provider-card" aria-label={provider.name} data-enabled={prefs.enabled}>
      <header className="provider-head">
        <strong>{provider.name}</strong>
        <span className="badge" data-location="cloud">Cloud</span>
        <span className="badge">{hasKey ? `Key: ${provider.key?.source === "env" ? "from environment" : "saved"}` : "No key"}</span>
      </header>
      <p className="setting-hint">{provider.billing_note}</p>
      <p className="setting-hint">
        Privacy: {provider.privacy.summary}
        {provider.privacy.policy_url ? <span className="policy-url"> Policy: {provider.privacy.policy_url}</span> : null}
      </p>
      {!provider.available && provider.unavailable_reason ? (
        <p className="drawer-error">Paused: {provider.unavailable_reason}</p>
      ) : null}

      {id === "gemini" ? (
        <p className="setting-hint">
          {hasKey
            ? "The key is read by ZORO's backend and is never shown here."
            : "The key is not entered here. Set GEMINI_API_KEY in your Windows environment, then restart ZORO."}
        </p>
      ) : provider.needs_key || id === "custom" ? (
        <div className="key-row">
          <input
            ref={keyInput}
            type="password"
            autoComplete="off"
            spellCheck={false}
            placeholder={hasKey ? "Replace API key" : id === "custom" ? "API key (optional)" : "Paste API key"}
            aria-label={`${provider.name} API key`}
            onKeyDown={(e) => e.key === "Enter" && saveKey()}
          />
          <button type="button" className="chip" onClick={saveKey}>Save key</button>
          {hasKey && provider.key?.source === "keyring" ? (
            <button type="button" className="chip" onClick={() => run(api.deleteKey(id), "Key removed")}>Remove</button>
          ) : null}
        </div>
      ) : null}

      {id === "custom" ? (
        <label className="setting-row">
          <span className="setting-label">Server address</span>
          <input
            type="url"
            defaultValue={prefs.base_url ?? ""}
            placeholder="http://127.0.0.1:1234/v1"
            aria-label="Custom server address"
            onBlur={(e) => patch({ base_url: e.target.value.trim() || null })}
          />
        </label>
      ) : null}

      <label className="setting-row">
        <span>
          <span className="setting-label">Use this provider</span>
          <span className="setting-hint">{ready ? "Only used when cloud AI is allowed" : "Add a key first"}</span>
        </span>
        <input
          type="checkbox"
          role="switch"
          className="switch"
          checked={prefs.enabled}
          disabled={!ready && !prefs.enabled}
          aria-label={`Use ${provider.name}`}
          onChange={(e) => patch({ enabled: e.target.checked })}
        />
      </label>

      {id !== "claude" && id !== "openrouter" && id !== "gemini" ? (
        <label className="setting-row">
          <span className="setting-label">Billing</span>
          <select
            value={prefs.billing ?? ""}
            aria-label={`${provider.name} billing`}
            onChange={(e) => patch({ billing: (e.target.value || null) as ProviderPrefs["billing"] })}
          >
            <option value="">{id === "custom" ? "Not declared (blocked)" : "Free tier (default)"}</option>
            <option value="free_tier">Free tier</option>
            <option value="free">Free</option>
            <option value="paid">Paid</option>
          </select>
        </label>
      ) : null}
      {prefs.billing === "paid" || id === "claude" || id === "gemini" ? (
        <>
          {priceInput("input_price_per_mtok", "Input $ / million tokens")}
          {priceInput("output_price_per_mtok", "Output $ / million tokens")}
        </>
      ) : null}

      {modelSelect("fast_model", "Fast model")}
      {modelSelect("deep_model", "Deep model")}

      <div className="key-row">
        <button type="button" className="chip" disabled={!ready} onClick={loadModels}>Load models</button>
        <button type="button" className="chip" disabled={!ready} onClick={test}>Test connection</button>
      </div>
      {message ? <p className="setting-hint" role="status">{message}</p> : null}
    </article>
  );
}

// --- memories ----------------------------------------------------------------------------

export function MemoriesSection({ api }: { api: AiApi }) {
  const [items, setItems] = useState<Memory[] | null>(null);
  const [query, setQuery] = useState("");
  const [confirming, setConfirming] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    (q: string) => api.memories(q || undefined).then(setItems).catch((e: unknown) => setError(errorText(e))),
    [api],
  );
  useEffect(() => void load(""), [load]);

  const remove = (id: number) => {
    api
      .deleteMemory(id)
      .then(() => setItems((list) => (list ?? []).filter((m) => m.id !== id)))
      .catch((e: unknown) => setError(errorText(e)))
      .finally(() => setConfirming(null));
  };

  return (
    <div className="memories">
      <input
        type="search"
        value={query}
        placeholder="Search memories"
        aria-label="Search memories"
        onChange={(e) => {
          setQuery(e.target.value);
          void load(e.target.value);
        }}
      />
      {error ? <p className="drawer-error" role="alert">{error}</p> : null}
      {items === null ? (
        <p className="empty">Loading…</p>
      ) : items.length === 0 ? (
        <p className="empty">ZORO hasn't saved any memories yet.</p>
      ) : (
        <ul className="memory-list">
          {items.map((m) => (
            <li key={m.id}>
              <span>
                {m.content}
                <span className="setting-hint">{m.kind} · saved by {m.source === "user" ? "you" : "ZORO"}</span>
              </span>
              {confirming === m.id ? (
                <button type="button" className="chip danger" onClick={() => remove(m.id)}>Confirm delete</button>
              ) : (
                <button type="button" className="chip" onClick={() => setConfirming(m.id)} aria-label={`Delete memory ${m.id}`}>
                  Delete
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// --- main section ------------------------------------------------------------------------

interface AiSettingsProps {
  settings: UserSettings;
  api: AiApi;
  onChange(patch: SettingsPatch): Promise<void>;
}

export function AiSettings({ settings, api, onChange }: AiSettingsProps) {
  const [providers, setProviders] = useState<ProviderView[]>([]);
  const [usage, setUsage] = useState<UsageView | null>(null);
  const [pendingMode, setPendingMode] = useState<AiMode | null>(null);
  const [confirmPaid, setConfirmPaid] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(() => {
    api.providers().then(setProviders).catch((e: unknown) => setError(errorText(e)));
    api.usage().then(setUsage).catch(() => setUsage(null));
  }, [api]);
  useEffect(reload, [reload]);

  const apply = (patch: SettingsPatch) => {
    setError(null);
    return onChange(patch).catch((e: unknown) => setError(errorText(e)));
  };

  const chooseMode = (mode: AiMode) => {
    if (mode !== "local_only" && !settings.cloud_consent_at) {
      setPendingMode(mode);
      return;
    }
    void apply({ ai_mode: mode });
  };

  const acceptConsent = () => {
    const mode = pendingMode;
    setPendingMode(null);
    api
      .giveCloudConsent()
      .then(() => apply({ ai_mode: mode ?? "auto" }))
      .catch((e: unknown) => setError(errorText(e)));
  };

  const revokeConsent = () => {
    api
      .revokeCloudConsent()
      .then(() => apply({}))
      .catch((e: unknown) => setError(errorText(e)));
  };

  const cloudProviders = providers.filter((p) => p.location === "cloud");
  const mode = MODES.find((m) => m.value === settings.ai_mode);

  return (
    <>
      {error ? <p className="drawer-error" role="alert">{error}</p> : null}

      <fieldset className="setting-group">
        <legend>AI mode</legend>
        <label className="setting-row">
          <span>
            <span className="setting-label">Where answers come from</span>
            <span className="setting-hint">{mode?.hint}</span>
          </span>
          <select value={settings.ai_mode} aria-label="AI mode" onChange={(e) => chooseMode(e.target.value as AiMode)}>
            {MODES.map((m) => (
              <option key={m.value} value={m.value}>{m.label}</option>
            ))}
          </select>
        </label>
        {settings.ai_mode === "pinned" ? (
          <label className="setting-row">
            <span className="setting-label">Pinned provider</span>
            <select
              value={settings.pinned_provider ?? ""}
              aria-label="Pinned provider"
              onChange={(e) => void apply({ pinned_provider: (e.target.value || null) as UserSettings["pinned_provider"] })}
            >
              <option value="">Choose…</option>
              {providers.map((p) => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
          </label>
        ) : null}
        <label className="setting-row">
          <span>
            <span className="setting-label">Local model (Ollama)</span>
            <span className="setting-hint">Default qwen2.5:3b; qwen3:4b is an alternative to benchmark</span>
          </span>
          <input
            type="text"
            defaultValue={settings.local_model}
            aria-label="Local model"
            onBlur={(e) => e.target.value.trim() !== settings.local_model && void apply({ local_model: e.target.value.trim() })}
          />
        </label>
        {settings.cloud_consent_at ? (
          <p className="setting-hint">
            Cloud allowed since {new Date(settings.cloud_consent_at).toLocaleString()}.{" "}
            <button type="button" className="chip" onClick={revokeConsent}>Revoke and go local only</button>
          </p>
        ) : null}
      </fieldset>

      <fieldset className="setting-group">
        <legend>Spending</legend>
        <label className="setting-row">
          <span>
            <span className="setting-label">Allow paid models</span>
            <span className="setting-hint">Off by default. Paid models are never used as a fallback.</span>
          </span>
          <input
            type="checkbox"
            role="switch"
            className="switch"
            aria-label="Allow paid models"
            checked={settings.allow_paid}
            onChange={(e) => (e.target.checked ? setConfirmPaid(true) : void apply({ allow_paid: false }))}
          />
        </label>
        {confirmPaid ? (
          <div className="confirm-box" role="alertdialog" aria-label="Confirm paid use">
            <p>
              Paid models charge your provider account per message. ZORO blocks any request that could take this month
              over your budget, and never uses a model whose price is unknown.
            </p>
            <button type="button" className="chip" onClick={() => setConfirmPaid(false)}>Cancel</button>
            <button
              type="button"
              className="send-button"
              onClick={() => {
                setConfirmPaid(false);
                void apply({ allow_paid: true });
              }}
            >
              Allow paid models
            </button>
          </div>
        ) : null}
        <label className="setting-row">
          <span>
            <span className="setting-label">Monthly limit (₹)</span>
            <span className="setting-hint">Cloud requests stop here. ₹200 is the most it can be.</span>
          </span>
          <input
            type="number"
            min={0}
            max={200}
            step="10"
            defaultValue={settings.monthly_budget_inr}
            aria-label="Monthly limit in rupees"
            onBlur={(e) => {
              const value = Number(e.target.value);
              if (e.target.value && value !== settings.monthly_budget_inr) void apply({ monthly_budget_inr: value });
            }}
          />
        </label>
        <label className="setting-row">
          <span>
            <span className="setting-label">Rupees per US dollar</span>
            <span className="setting-hint">ZORO adds 25% for tax and bank charges</span>
          </span>
          <input
            type="number"
            min={80}
            max={200}
            step="1"
            defaultValue={settings.usd_inr_rate}
            aria-label="Rupees per US dollar"
            onBlur={(e) => {
              const value = Number(e.target.value);
              if (e.target.value && value !== settings.usd_inr_rate) void apply({ usd_inr_rate: value });
            }}
          />
        </label>
        {usage ? (
          <div className="usage">
            <p className="setting-hint">
              {usage.usage.month}: about {formatInr(usage.spent_inr)} of {formatInr(usage.limit_inr)} used, {formatInr(usage.remaining_inr)} left
            </p>
            <ul>
              {usage.usage.providers.map((p) => (
                <li key={p.provider} className="setting-hint">
                  {p.provider}: {p.requests} requests, {p.input_tokens + p.output_tokens} tokens, {formatUsd(p.cost_usd)}
                  {p.estimated_requests ? ` (${p.estimated_requests} estimated)` : ""}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </fieldset>

      <fieldset className="setting-group">
        <legend>Cloud providers</legend>
        <p className="setting-hint">
          Keys are stored in Windows Credential Manager and never shown again. A key alone does nothing until you switch the
          provider on and allow cloud AI.
        </p>
        {cloudProviders.map((p) => (
          <ProviderCard key={p.id} provider={p} api={api} onChanged={reload} />
        ))}
      </fieldset>

      <fieldset className="setting-group">
        <legend>Memories</legend>
        <MemoriesSection api={api} />
      </fieldset>

      {pendingMode ? (
        <ConsentModal providers={providers} onAccept={acceptConsent} onCancel={() => setPendingMode(null)} />
      ) : null}
    </>
  );
}

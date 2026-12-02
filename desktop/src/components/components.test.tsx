import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ASSISTANT_STATES } from "../lib/types";
import { ConversationPanel } from "./ConversationPanel";
import { Reactor, STATE_LABELS } from "./Reactor";
import { StatusBar } from "./StatusBar";

describe("Reactor", () => {
  it.each(ASSISTANT_STATES)("renders the %s state", (state) => {
    render(<Reactor state={state} />);
    const reactor = screen.getByRole("img", { name: `ZORO: ${STATE_LABELS[state]}` });
    expect(reactor).toHaveAttribute("data-state", state);
  });

  it("clamps the audio level", () => {
    render(<Reactor state="listening" level={4} />);
    expect(screen.getByRole("img").style.getPropertyValue("--level")).toBe("1");
  });
});

describe("ConversationPanel", () => {
  it("sends on Enter and clears the draft when accepted", () => {
    const onSend = vi.fn(() => true);
    render(<ConversationPanel messages={[]} online onSend={onSend} />);
    const box = screen.getByLabelText("Message ZORO");
    fireEvent.change(box, { target: { value: "Mere laptop mein kitni RAM hai?" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onSend).toHaveBeenCalledWith("Mere laptop mein kitni RAM hai?");
    expect(box).toHaveValue("");
  });

  it("keeps the draft when sending fails and allows Shift+Enter newlines", () => {
    const onSend = vi.fn(() => false);
    render(<ConversationPanel messages={[]} online onSend={onSend} />);
    const box = screen.getByLabelText("Message ZORO");
    fireEvent.change(box, { target: { value: "hello" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(box).toHaveValue("hello");
  });

  it("disables typing while offline and shows the microphone as unavailable without voice", () => {
    render(<ConversationPanel messages={[]} online={false} onSend={() => true} />);
    expect(screen.getByLabelText("Message ZORO")).toBeDisabled();
    expect(screen.getByRole("button", { name: /Voice input/ })).toBeDisabled();
  });

  it("renders messages", () => {
    render(
      <ConversationPanel
        online
        onSend={() => true}
        messages={[
          { id: "1", role: "user", kind: "message", text: "Aaj mera schedule kya hai?", at: 0 },
          { id: "2", role: "zoro", kind: "system", text: "Phase 2 notice", at: 0 },
        ]}
      />,
    );
    expect(screen.getByText("Aaj mera schedule kya hai?")).toBeInTheDocument();
    expect(screen.getByText("Phase 2 notice").closest("li")).toHaveAttribute("data-kind", "system");
  });
});

describe("StatusBar", () => {
  it("shows each component with a readable status", () => {
    render(
      <StatusBar
        components={[
          { name: "database", status: "ok", detail: "SQLite schema v1" },
          { name: "voice", status: "not_implemented", detail: "Phase 3" },
        ]}
      />,
    );
    expect(screen.getByText("Memory DB")).toBeInTheDocument();
    expect(screen.getByText("Not built yet")).toBeInTheDocument();
  });
});

import { ActionIcon, Group, Loader, Paper, ScrollArea, Stack, Text, Textarea } from "@mantine/core";
import { IconMessageChatbot, IconSend, IconX } from "@tabler/icons-react";
import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { ApiError } from "./api";

type Source = { id: number; title: string };
type Msg = { role: "user" | "assistant"; text: string; sources?: Source[] };

type StreamEvent = { sources?: Source[]; text?: string; error?: string };

/** Asks the assistant and hands over each piece of the answer as it arrives. */
async function streamAnswer(question: string, onEvent: (e: StreamEvent) => void): Promise<void> {
  const res = await fetch("/api/v1/kb/ask/stream", {
    method: "POST",
    headers: { "X-Requested-With": "desk", "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
  if (!res.ok || !res.body) {
    const data = await res.json().catch(() => ({}));
    const detail = typeof data.detail === "string" ? data.detail : "The assistant could not answer";
    throw new ApiError(res.status, data.code ?? "error", detail);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const events = buffer.split("\n\n");
    buffer = events.pop() ?? ""; // the last piece may be incomplete
    for (const e of events) onEvent(JSON.parse(e.replace(/^data: /, "")) as StreamEvent);
  }
}

/** Floating policy assistant: ask free-text questions, answered from the knowledge base. */
export default function PolicyChat() {
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<Msg[]>([]);
  const viewport = useRef<HTMLDivElement>(null);

  const [writing, setWriting] = useState(false); // the answer has started to appear
  const ask = useMutation({
    mutationFn: (question: string) => {
      let answer: Msg | null = null;
      const show = (next: Msg) => {
        const isFirst = answer === null;
        answer = next;
        setWriting(true);
        setMessages((m) => [...(isFirst ? m : m.slice(0, -1)), next]);
      };
      let sources: Source[] = [];
      let text = "";
      return streamAnswer(question, (e) => {
        if (e.sources) sources = e.sources;
        if (e.text) text += e.text;
        if (e.error) text += `\n⚠ ${e.error}`;
        if (text.trim()) show({ role: "assistant", text, sources });
      }).then(() => {
        if (!answer) throw new Error("The assistant returned no answer. Please try again.");
      });
    },
    onError: (e: Error) => setMessages((m) => [...m, { role: "assistant", text: `⚠ ${e.message}` }]),
    onSettled: () => setWriting(false),
  });

  useEffect(() => {
    viewport.current?.scrollTo({ top: viewport.current.scrollHeight, behavior: "smooth" });
  }, [messages, ask.isPending]);

  const send = () => {
    const q = input.trim();
    if (!q || ask.isPending) return;
    setMessages((m) => [...m, { role: "user", text: q }]);
    setInput("");
    ask.mutate(q);
  };

  if (!open) {
    return (
      <ActionIcon
        size={56}
        radius="xl"
        variant="filled"
        onClick={() => setOpen(true)}
        aria-label="Ask the policy assistant"
        style={{ position: "fixed", right: 24, bottom: 24, zIndex: 200, boxShadow: "var(--mantine-shadow-lg)" }}
      >
        <IconMessageChatbot size={28} />
      </ActionIcon>
    );
  }

  return (
    <Paper
      withBorder
      shadow="lg"
      radius="md"
      style={{
        position: "fixed",
        right: 24,
        bottom: 24,
        zIndex: 200,
        width: "min(380px, calc(100vw - 24px))",
        maxWidth: "calc(100vw - 48px)",
        height: 520,
        maxHeight: "calc(100vh - 48px)",
        display: "flex",
        flexDirection: "column",
        overflow: "hidden",
      }}
    >
      <Group justify="space-between" p="sm" style={{ borderBottom: "1px solid var(--mantine-color-default-border)" }}>
        <Group gap={8}>
          <IconMessageChatbot size={20} />
          <Text fw={600} size="sm">
            Policy assistant
          </Text>
        </Group>
        <ActionIcon variant="subtle" color="gray" onClick={() => setOpen(false)} aria-label="Close">
          <IconX size={18} />
        </ActionIcon>
      </Group>

      <ScrollArea viewportRef={viewport} style={{ flex: 1 }} p="sm">
        <Stack gap="sm">
          {messages.length === 0 && (
            <Text c="dimmed" size="sm">
              Ask about returns, warranty, shipping or any policy on file — I answer from the knowledge base.
            </Text>
          )}
          {messages.map((m, i) => (
            <Paper
              key={i}
              p="xs"
              radius="md"
              bg={m.role === "user" ? "var(--mantine-primary-color-light)" : "var(--mantine-color-default-hover)"}
              style={{ alignSelf: m.role === "user" ? "flex-end" : "flex-start", maxWidth: "90%" }}
            >
              <Text size="sm" style={{ whiteSpace: "pre-wrap" }}>
                {m.text}
              </Text>
              {m.sources && m.sources.length > 0 && (
                <Text c="dimmed" size="xs" mt={6}>
                  Sources: {m.sources.map((s) => s.title).join(", ")}
                </Text>
              )}
            </Paper>
          ))}
          {ask.isPending && !writing && (
            <Group gap={6}>
              <Loader size="xs" />
              <Text c="dimmed" size="sm">
                Looking through the policies…
              </Text>
            </Group>
          )}
        </Stack>
      </ScrollArea>

      <Group gap={6} p="sm" align="flex-end" style={{ borderTop: "1px solid var(--mantine-color-default-border)" }}>
        <Textarea
          style={{ flex: 1 }}
          placeholder="Ask a policy question…"
          autosize
          minRows={1}
          maxRows={4}
          value={input}
          onChange={(e) => setInput(e.currentTarget.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send();
            }
          }}
        />
        <ActionIcon size={36} variant="filled" onClick={send} disabled={!input.trim() || ask.isPending} aria-label="Send">
          <IconSend size={18} />
        </ActionIcon>
      </Group>
    </Paper>
  );
}

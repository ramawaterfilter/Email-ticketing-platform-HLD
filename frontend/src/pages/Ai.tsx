import {
  Alert,
  Anchor,
  Badge,
  Button,
  Card,
  Divider,
  Group,
  NumberInput,
  PasswordInput,
  SegmentedControl,
  Stack,
  Switch,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { api } from "../api";

type LlmSettings = {
  provider: string | null;
  model: string | null;
  base_url: string | null;
  configured: boolean;
  apply_priority: boolean;
  fast: boolean;
  draft_every_mail: boolean;
  temperature: number | null;
  max_tokens: number;
  kb_passages: number;
  embedding_model: string | null;
  embedding_base_url: string | null;
  embedding_configured: boolean;
};

// A few common OpenAI-compatible endpoints, shown as hints.
const PRESETS = [
  { label: "OpenAI (ChatGPT)", base: "https://api.openai.com/v1", model: "gpt-4o" },
  { label: "NVIDIA NIM", base: "https://integrate.api.nvidia.com/v1", model: "nvidia/nemotron-3.5-lightning-30b-a3b" },
  { label: "NVIDIA NIM (more accurate)", base: "https://integrate.api.nvidia.com/v1", model: "nvidia/nemotron-3-ultra-550b-a55b" },
  { label: "OpenRouter", base: "https://openrouter.ai/api/v1", model: "openai/gpt-4o" },
  { label: "Groq", base: "https://api.groq.com/openai/v1", model: "llama-3.3-70b-versatile" },
  { label: "Local (Ollama)", base: "http://localhost:11434/v1", model: "llama3.1" },
];

export default function Ai() {
  const queryClient = useQueryClient();
  const current = useQuery({ queryKey: ["llm"], queryFn: () => api<LlmSettings>("/settings/llm") });

  const [provider, setProvider] = useState("anthropic");
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [applyPriority, setApplyPriority] = useState(true);
  const [fast, setFast] = useState(true);
  const [draftEveryMail, setDraftEveryMail] = useState(true);
  // "" = left blank, which means the default.
  const [temperature, setTemperature] = useState<number | string>("");
  const [maxTokens, setMaxTokens] = useState<number | string>("");
  const [kbPassages, setKbPassages] = useState<number | string>("");
  const [embeddingModel, setEmbeddingModel] = useState("");
  const [embeddingBaseUrl, setEmbeddingBaseUrl] = useState("");
  const [embeddingKey, setEmbeddingKey] = useState("");
  const [testResult, setTestResult] = useState<string | null>(null);

  useEffect(() => {
    if (current.data) {
      setProvider(current.data.provider ?? "anthropic");
      setModel(current.data.model ?? "");
      setBaseUrl(current.data.base_url ?? "");
      setApplyPriority(current.data.apply_priority);
      setFast(current.data.fast);
      setDraftEveryMail(current.data.draft_every_mail);
      setTemperature(current.data.temperature ?? "");
      setMaxTokens(current.data.max_tokens);
      setKbPassages(current.data.kb_passages);
      setEmbeddingModel(current.data.embedding_model ?? "");
      setEmbeddingBaseUrl(current.data.embedding_base_url ?? "");
    }
  }, [current.data]);

  const save = useMutation({
    onMutate: () => setTestResult(null), // it describes the previous settings
    mutationFn: () =>
      api("/settings/llm", "PUT", {
        provider,
        model: model.trim() || null,
        base_url: provider === "openai" ? baseUrl.trim() || null : null,
        apply_priority: applyPriority,
        fast,
        draft_every_mail: draftEveryMail,
        temperature: temperature === "" ? null : Number(temperature),
        max_tokens: maxTokens === "" ? null : Number(maxTokens),
        kb_passages: kbPassages === "" ? null : Number(kbPassages),
        embedding_model: embeddingModel.trim(),
        embedding_base_url: embeddingBaseUrl.trim(),
        // Only send keys if the admin typed one, so saving other fields keeps them.
        ...(apiKey ? { api_key: apiKey } : {}),
        ...(embeddingKey ? { embedding_api_key: embeddingKey } : {}),
      }),
    onSuccess: () => {
      setApiKey("");
      setEmbeddingKey("");
      setTestResult(null);
      queryClient.invalidateQueries({ queryKey: ["llm"] });
    },
  });

  const test = useMutation({
    mutationFn: () => api<{ ok: boolean; sample: string }>("/settings/llm/test", "POST"),
    onSuccess: (r) => setTestResult(`✓ Connected. Sample: "${r.sample}"`),
    onError: (e: Error) => setTestResult(`✗ ${e.message}`),
  });

  const configured = current.data?.configured;

  return (
    <Stack maw={640}>
      <Group justify="space-between">
        <Title order={3}>AI assistant</Title>
        {configured ? <Badge color="green">Connected</Badge> : <Badge color="gray">Not configured</Badge>}
      </Group>
      <Text c="dimmed" size="sm">
        The assistant drafts a suggested reply for each customer message, using that store's policies. A human always
        reviews and sends. Connect Claude, or any OpenAI-compatible provider (ChatGPT, NVIDIA, OpenRouter, Groq, a local
        model, …).
      </Text>

      <Card withBorder>
        <Stack>
          <SegmentedControl
            value={provider}
            onChange={setProvider}
            data={[
              { value: "anthropic", label: "Claude (Anthropic)" },
              { value: "openai", label: "OpenAI-compatible" },
            ]}
          />

          {provider === "openai" && (
            <>
              <TextInput
                label="API base URL"
                description="The provider's OpenAI-compatible endpoint"
                placeholder="https://api.openai.com/v1"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.currentTarget.value)}
              />
              <Group gap="xs">
                <Text size="xs" c="dimmed">
                  Presets:
                </Text>
                {PRESETS.map((p) => (
                  <Anchor
                    key={p.label}
                    size="xs"
                    onClick={() => {
                      setBaseUrl(p.base);
                      setModel(p.model);
                    }}
                  >
                    {p.label}
                  </Anchor>
                ))}
              </Group>
            </>
          )}

          <TextInput
            label="Model"
            placeholder={provider === "anthropic" ? "claude-opus-5-5" : "gpt-4o"}
            value={model}
            onChange={(e) => setModel(e.currentTarget.value)}
          />
          <PasswordInput
            label="API key"
            description={configured ? "A key is saved. Leave blank to keep it, or enter a new one." : undefined}
            placeholder={configured ? "•••••••• (saved)" : provider === "anthropic" ? "sk-ant-…" : "sk-…"}
            value={apiKey}
            onChange={(e) => setApiKey(e.currentTarget.value)}
          />

          <Switch
            label="Fast answers"
            description="Reasoning models think for a long time before they write. This keeps that short, so chat, drafts and summaries come many times faster. Turn it off if the answers are not careful enough. Has no effect on models that do not think first."
            checked={fast}
            onChange={(e) => setFast(e.currentTarget.checked)}
          />
          <Switch
            label="Draft a reply for every new mail"
            description="Turn this off to use far fewer tokens: the draft is then written when someone opens the ticket, which takes a few seconds. The AI's priority tag comes with the draft, so tickets nobody has opened stay on normal and do not show up under High intent."
            checked={draftEveryMail}
            onChange={(e) => setDraftEveryMail(e.currentTarget.checked)}
          />
          <Switch
            label="Set ticket priority from the AI classification"
            description="Applies the AI's low/normal/high/urgent rating to new tickets. Never overrides a priority an agent set by hand."
            checked={applyPriority}
            onChange={(e) => setApplyPriority(e.currentTarget.checked)}
          />

          <Divider my="xs" label="Answer tuning" labelPosition="left" />
          {provider === "openai" && (
            <>
              <NumberInput
                label="Temperature"
                description="0 gives the same careful answer every time; higher varies the wording and makes mistakes more likely. Leave blank for automatic: 0 with Fast answers on, the model's own default with it off."
                placeholder="Automatic"
                min={0}
                max={2}
                step={0.1}
                decimalScale={2}
                value={temperature}
                onChange={setTemperature}
              />
              <NumberInput
                label="Longest answer (tokens)"
                description="Hidden thinking counts too, so with Fast answers off a low limit can leave no room for the answer. Leave blank for 8,000."
                placeholder="8,000"
                min={500}
                max={32000}
                step={500}
                allowDecimal={false}
                thousandSeparator=","
                value={maxTokens}
                onChange={setMaxTokens}
              />
            </>
          )}
          {embeddingModel.trim() && (
            <NumberInput
              label="Knowledge base passages per answer"
              description="How many of the best matching passages the AI gets to read. More finds rare details but costs more tokens and can distract the model. Leave blank for 24."
              placeholder="24"
              min={3}
              max={60}
              allowDecimal={false}
              value={kbPassages}
              onChange={setKbPassages}
            />
          )}

          <Divider my="xs" label="Embeddings — semantic search over the knowledge base" labelPosition="left" />
          <TextInput
            label="Embedding model"
            description="Turns on semantic search over the knowledge base, so a large policy library scales — only the most relevant passages go into each draft. For a local model: run it in Ollama and set the endpoint below to http://localhost:11434/v1. Leave blank to inject whole documents. After a change the documents are embedded again by themselves."
            placeholder="e.g. mxbai-embed-large (Ollama) or text-embedding-3-small (OpenAI)"
            value={embeddingModel}
            onChange={(e) => setEmbeddingModel(e.currentTarget.value)}
          />
          {embeddingModel.trim() && (
            <>
              <TextInput
                label="Embedding endpoint (optional)"
                description="Leave blank to reuse the endpoint above. Set this to use a different embeddings provider (e.g. OpenAI's https://api.openai.com/v1) while chat stays on the provider above."
                placeholder="https://api.openai.com/v1"
                value={embeddingBaseUrl}
                onChange={(e) => setEmbeddingBaseUrl(e.currentTarget.value)}
              />
              <PasswordInput
                label="Embedding API key (optional)"
                description={
                  current.data?.embedding_configured
                    ? "A separate embedding key is saved. Leave blank to keep it."
                    : "Leave blank to reuse the key above, or enter a key for the embedding endpoint."
                }
                placeholder={current.data?.embedding_configured ? "•••••••• (saved)" : "sk-…"}
                value={embeddingKey}
                onChange={(e) => setEmbeddingKey(e.currentTarget.value)}
              />
            </>
          )}

          {save.isPending && embeddingModel.trim() && (
            <Text size="xs" c="dimmed">
              Checking that the embedding model works with these settings…
            </Text>
          )}
          {save.isError && (
            <Alert color="red" title="Settings not saved" withCloseButton onClose={() => save.reset()}>
              {(save.error as Error).message.replace(/^Nothing was saved\. /, "")}
            </Alert>
          )}
          {save.isSuccess && !testResult && (
            <Alert color="green" withCloseButton onClose={() => save.reset()}>
              Settings saved.
            </Alert>
          )}
          {testResult && <Alert color={testResult.startsWith("✓") ? "green" : "red"}>{testResult}</Alert>}

          <Group justify="space-between">
            <Button
              variant="default"
              disabled={!configured}
              loading={test.isPending}
              onClick={() => {
                setTestResult(null);
                test.mutate();
              }}
            >
              Test connection
            </Button>
            <Button loading={save.isPending} onClick={() => save.mutate()}>
              Save
            </Button>
          </Group>
        </Stack>
      </Card>

      <Text size="xs" c="dimmed">
        The API key is stored encrypted and never shown again. Suggestions turn on as soon as a provider is connected;
        clear the key to turn them off.
      </Text>
    </Stack>
  );
}

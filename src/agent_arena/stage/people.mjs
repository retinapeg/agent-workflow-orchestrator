// Who is on the stage: a model as the engine names it ("claude:sonnet") turned into something
// a person would say ("Claude Sonnet"), plus the small phrases tiles use for what an agent is
// doing. Pure: no page, no network. The same file runs under Node for the tests.

// Every level either tool takes, in order. Which of them a model takes comes from the
// registry (what the tools themselves list), not from here.
export const EFFORTS = [
  { id: "low", name: "Light" },
  { id: "medium", name: "Balanced" },
  { id: "high", name: "Deep" },
  { id: "xhigh", name: "Deeper" },
  { id: "max", name: "Max" },
  { id: "ultra", name: "Ultra" },
  { id: "persistent", name: "Persistent" },
];

// The five the app offers first keep one colour and one mark everywhere.
const KNOWN = [
  [/^claude:.*fable/i, "fable", "Claude Fable", "Fable"],
  [/^claude:.*opus/i, "opus", "Claude Opus", "Opus"],
  [/^claude:.*sonnet/i, "sonnet", "Claude Sonnet", "Sonnet"],
  [/^claude:.*haiku/i, "haiku", "Claude Haiku", "Haiku"],
  [/^codex:.*astra/i, "astra", "Astra", "Astra"],
  [/^codex:.*sol/i, "sol", "Sol", "Sol"],
];

// "codex:gpt-6.3-astra" -> "6.3": which generation of a Codex model this is.
function generation(text) {
  const found = text.match(/gpt-(\d+(?:\.\d+)?)/i);
  return found ? found[1] : "";
}
const FAMILY = {
  claude: "Claude",
  anthropic: "Claude (API)",
  codex: "Codex",
  openai: "OpenAI (API)",
  scripted: "Script",
};

export function person(model) {
  const text = String(model || "").trim();
  const [provider, ...rest] = text.split(":");
  const named = rest.join(":");
  for (const [pattern, key, name, short] of KNOWN) {
    if (!pattern.test(text)) continue;
    const version = provider === "codex" ? generation(text) : "";
    return { key, name: version ? `GPT-${version} ${name}` : name, short: version ? `${short} ${version}` : short, family: provider, model: text };
  }
  // Anything else keeps a plain mark, so it is never mistaken for one of the five.
  const label = FAMILY[provider] || provider || "Agent";
  const plain = !named || named === "default";
  return {
    key: "plain",
    name: plain ? label : `${label} ${named}`,
    short: plain ? label : named,
    family: provider,
    model: text,
  };
}

export function effortName(id) {
  const found = EFFORTS.find((effort) => effort.id === id);
  return found ? found.name : "";
}

// A file as the agent saw it, without the run's own scaffolding in front.
export function shortPath(path) {
  const text = String(path || "").trim();
  const work = text.lastIndexOf("/work/");
  const inside = work >= 0 ? text.slice(work + 6) : text;
  const parts = inside.split("/").filter(Boolean);
  return parts.length > 2 ? `…/${parts.slice(-2).join("/")}` : parts.join("/") || inside;
}

function command(detail) {
  let text = String(detail || "").trim();
  const wrapped = text.match(/^\S*sh\s+-l?c\s+(['"])([\s\S]*)\1$/);
  if (wrapped) text = wrapped[2];
  text = text.replace(/\s+/g, " ");
  return text.length > 44 ? `${text.slice(0, 43)}…` : text;
}

// One line for what a tool use means, in the words a person would use.
export function activity(name, detail) {
  const tool = String(name || "").toLowerCase();
  const files = String(detail || "")
    .split(", ")
    .filter(Boolean);
  if (tool === "thinking") return "Thinking";
  if (tool === "read") return `Reading ${shortPath(files[0]) || "a file"}`;
  if (tool === "edit" || tool === "write" || tool === "multiedit") {
    const more = files.length > 1 ? ` and ${files.length - 1} more` : "";
    return `Editing ${shortPath(files[0]) || "a file"}${more}`;
  }
  if (tool === "grep" || tool === "glob") return "Searching the project";
  if (tool === "shell" || tool === "bash") return `Running ${command(detail) || "a command"}`;
  return name ? String(name) : "Working";
}

// The last complete sentence or line of what an agent has written so far.
export function lastLine(text) {
  const lines = String(text || "")
    .split("\n")
    .map((line) => line.replace(/^[#>*\-\s`]+/, "").trim())
    .filter((line) => line && !/^[{}\[\]`]+$/.test(line));
  const line = lines[lines.length - 1] || "";
  return line.length > 140 ? `${line.slice(0, 139)}…` : line;
}

export function seconds(value) {
  const total = Math.max(0, Math.round(Number(value) || 0));
  if (total < 60) return `${total} s`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} min${total % 60 && minutes < 10 ? ` ${total % 60} s` : ""}`;
  const hours = Math.floor(minutes / 60);
  return `${hours} h ${minutes % 60} min`;
}

export function money(value, estimated) {
  if (typeof value !== "number" && !(typeof value === "string" && value.trim())) return "";
  const amount = Number(value);
  if (!Number.isFinite(amount) || amount < 0) return "";
  const shown = amount >= 10 ? amount.toFixed(0) : amount.toFixed(2);
  return `${estimated ? "about " : ""}$${amount > 0 && amount < 0.01 ? "<0.01" : shown}`;
}

export function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many || `${one}s`}`;
}

// ---------------------------------------------------------------- maths in a preview

const TEX_WORDS = {
  alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε", theta: "θ", lambda: "λ", mu: "μ", nu: "ν", pi: "π", rho: "ρ", sigma: "σ", tau: "τ", phi: "φ", omega: "ω",
  Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Sigma: "Σ", Phi: "Φ", Omega: "Ω",
  approx: "≈", times: "×", cdot: "·", le: "≤", leq: "≤", ge: "≥", geq: "≥", neq: "≠", ne: "≠", pm: "±", infty: "∞", int: "∫", sum: "Σ", to: "→", rightarrow: "→", implies: "⇒", ldots: "…", dots: "…", cdots: "…", ell: "ℓ", partial: "∂", hbar: "ħ", sim: "∼", propto: "∝", degree: "°",
};
const SUPER = { 0: "⁰", 1: "¹", 2: "²", 3: "³", 4: "⁴", 5: "⁵", 6: "⁶", 7: "⁷", 8: "⁸", 9: "⁹", "+": "⁺", "-": "⁻", n: "ⁿ" };
const SUB = { 0: "₀", 1: "₁", 2: "₂", 3: "₃", 4: "₄", 5: "₅", 6: "₆", 7: "₇", 8: "₈", 9: "₉", "+": "₊", "-": "₋" };

// LaTeX as a person would read it aloud in one line: "\frac{T}{T_0} \approx 1.18" becomes
// "T/T₀ ≈ 1.18". It is for previews, where a line of markup tells nobody anything; the whole
// answer is shown as it was written.
export function plainMaths(text) {
  let out = String(text || "");
  if (!out.includes("\\") && !out.includes("$")) return out;
  const wrap = (part) => (/^\\?[\w.]+$/.test(part.trim()) ? part.trim() : `(${part.trim()})`);
  out = out.replace(/\\\[|\\\]|\\\(|\\\)|\$\$?/g, " ");
  out = out.replace(/\\(left|right|displaystyle|,|;|!|quad|qquad)/g, " ");
  for (let pass = 0; pass < 4; pass += 1) {
    out = out
      .replace(/\\(?:boxed|text|mathrm|mathbf|mathit|operatorname)\s*\{([^{}]*)\}/g, "$1")
      .replace(/\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}/g, (_, top, bottom) => `${wrap(top)}/${wrap(bottom)}`)
      .replace(/\\sqrt\s*\{([^{}]*)\}/g, (_, inner) => `√${wrap(inner)}`)
      .replace(/\\ddot\s*\{?\\?([A-Za-z]+)\}?/g, (_, name) => `${TEX_WORDS[name] || name}″`)
      .replace(/\\dot\s*\{?\\?([A-Za-z]+)\}?/g, (_, name) => `${TEX_WORDS[name] || name}′`);
  }
  out = out.replace(/\^\{([^{}]*)\}|\^(\w)/g, (whole, group, one) => {
    const value = group ?? one;
    return [...value].every((letter) => letter in SUPER) ? [...value].map((letter) => SUPER[letter]).join("") : `^${wrap(value)}`;
  });
  out = out.replace(/_\{([^{}]*)\}|_(\w)/g, (whole, group, one) => {
    const value = group ?? one;
    return [...value].every((letter) => letter in SUB) ? [...value].map((letter) => SUB[letter]).join("") : `_${value}`;
  });
  out = out.replace(/\\([A-Za-z]+)/g, (whole, name) => TEX_WORDS[name] ?? ` ${name} `); // sin, cos, ln
  return out.replace(/[{}]/g, "").replace(/[ \t]+/g, " ");
}

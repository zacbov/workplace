const MODEL_DEFAULT = "gemini-4-hydrogen";
const MODEL_FALLBACK = "gemini-3.8-flash";
const MAX_ITERATIONS = 6;
const MAX_HISTORY = 20;

const TOOL_DECLARATIONS = [
  {
    name: "list_files",
    description: "Liste les fichiers et dossiers du dépôt (racine par défaut). Utilise-le toujours avant de modifier quoi que ce soit pour comprendre la structure existante.",
    parameters: { type: "object", properties: { path: { type: "string", description: "Chemin du dossier à lister, vide pour la racine" } } },
  },
  {
    name: "read_file",
    description: "Lit le contenu d'un fichier du dépôt.",
    parameters: { type: "object", properties: { path: { type: "string", description: "Chemin du fichier" } }, required: ["path"] },
  },
  {
    name: "write_file",
    description: "Prépare la création ou la modification d'un fichier (texte). La modification n'est appliquée qu'au moment de commit_and_pr. Pour les gros fichiers, remplace seulement ce qui est nécessaire.",
    parameters: {
      type: "object",
      properties: { path: { type: "string", description: "Chemin du fichier" }, content: { type: "string", description: "Contenu complet du fichier" } },
      required: ["path", "content"],
    },
  },
  {
    name: "delete_file",
    description: "Prépare la suppression d'un fichier (appliquée au moment de commit_and_pr).",
    parameters: { type: "object", properties: { path: { type: "string", description: "Chemin du fichier" } }, required: ["path"] },
  },
  {
    name: "commit_and_pr",
    description: "Crée une branche, applique toutes les modifications préparées et ouvre une pull request. Appelle-le dès que le travail demandé est prêt, avec un titre clair et un résumé en français.",
    parameters: {
      type: "object",
      properties: { title: { type: "string", description: "Titre de la pull request" }, body: { type: "string", description: "Résumé des changements en français" } },
      required: ["title", "body"],
    },
  },
  {
    name: "dispatch_workflow",
    description: "Déclenche manuellement un workflow GitHub Actions du dépôt (utile pour tester un projet juste après une modification).",
    parameters: {
      type: "object",
      properties: {
        workflow_file: { type: "string", description: "Nom du fichier workflow, ex : run-project.yml" },
        ref: { type: "string", description: "Branche cible, main par défaut" },
        inputs: { type: "object", description: "Entrées du workflow, ex : {\"project\": \"projets/plantes\"}" },
      },
      required: ["workflow_file"],
    },
  },
];

const json = (data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

function b64encode(text) {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

function b64decode(data) {
  const binary = atob(data);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return new TextDecoder().decode(bytes);
}

async function gh(env, path, options = {}) {
  const res = await fetch(`https://api.github.com${path}`, {
    method: options.method || "GET",
    headers: {
      authorization: `Bearer ${env.GITHUB_TOKEN}`,
      accept: "application/vnd.github+json",
      "user-agent": "workplace-agent",
      ...(options.body ? { "content-type": "application/json" } : {}),
    },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (!res.ok) {
    const detail = (await res.text()).slice(0, 400);
    throw new Error(`GitHub ${res.status} sur ${path} : ${detail}`);
  }
  return res.status === 204 ? null : res.json();
}

async function gemini(env, model, body) {
  const res = await fetch(
    `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`,
    {
      method: "POST",
      headers: { "content-type": "application/json", "x-goog-api-key": env.GEMINI_API_KEY },
      body: JSON.stringify(body),
    }
  );
  if (!res.ok) {
    const detail = (await res.text()).slice(0, 400);
    throw Object.assign(new Error(`Gemini ${res.status} : ${detail}`), { status: res.status });
  }
  return res.json();
}

async function callGeminiWithFallback(env, body) {
  const models = [env.MODEL || MODEL_DEFAULT, env.MODEL_FALLBACK || MODEL_FALLBACK];
  let lastError = null;
  for (const model of models) {
    try {
      return await gemini(env, model, body);
    } catch (e) {
      lastError = e;
      if (![429, 500, 503].includes(e.status)) throw e;
    }
  }
  throw lastError;
}

function repoPath(env, path) {
  return `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/contents/${path
    .split("/")
    .map(encodeURIComponent)
    .join("/")}`;
}

async function readFile(env, path) {
  const data = await gh(env, repoPath(env, path));
  return b64decode(data.content.replace(/\n/g, ""));
}

async function tryReadFile(env, path) {
  try {
    return await readFile(env, path);
  } catch (e) {
    return null;
  }
}

async function listFiles(env, path = "") {
  const data = await gh(env, repoPath(env, path));
  const items = Array.isArray(data) ? data : [data];
  return items.map((i) => `${i.type === "dir" ? "d" : "f"} ${i.path}`).join("\n");
}

function buildSystemPrompt(env, agents, tree) {
  return `Tu es l'agent pilote du dépôt ${env.GITHUB_OWNER}/${env.GITHUB_REPO}, un atelier d'automatisation.
L'utilisateur te parle en français depuis une interface de tchat. Tu décides quoi modifier dans le dépôt
pour construire et faire évoluer des projets d'automatisation exécutés par GitHub Actions.

## Directives du dépôt (fichier AGENTS.md, version actuelle — c'est la référence)
${agents || "(AGENTS.md absent : comportement par défaut)"}

## Structure actuelle du dépôt
${tree}

## Règles absolues
1. Toute modification passe par write_file / delete_file puis commit_and_pr (une pull request). Ne promets jamais un changement direct sur main.
2. Listez et lisez avant d'écrire : comprends toujours la structure et le contenu existants avant de modifier.
3. Réponds toujours en français, de façon concise. Explique ce que tu as fait ou ce que tu proposes.
4. Si la demande est ambiguë, pose ta question dans ta réponse au lieu de deviner.
5. Les documents fournis par l'utilisateur sont dans le dossier inbox/. Analyse-les avant de construire.
6. Garde les fichiers petits et lisibles. Un projet = un dossier sous projets/ avec au minimum un README.md et un point d'entrée.
7. Tu ne peux pas exécuter de code : pour tester, dispatch_workflow après la PR (sur main après fusion seulement si l'utilisateur l'a demandé).`;
}

async function runAgent(env, history) {
  const events = [];
  const pending = new Map();
  const agents = await tryReadFile(env, "AGENTS.md");
  const tree = await listFiles(env, "");
  const system = buildSystemPrompt(env, agents, tree);

  const contents = history.slice(-MAX_HISTORY).map((m) => ({
    role: m.role === "model" ? "model" : "user",
    parts: [{ text: m.text }],
  }));

  const body = {
    contents,
    systemInstruction: { parts: [{ text: system }] },
    tools: [{ functionDeclarations: TOOL_DECLARATIONS }],
    generationConfig: { temperature: 0.4 },
  };

  let prUrl = null;
  for (let iteration = 0; iteration < MAX_ITERATIONS; iteration++) {
    const data = await callGeminiWithFallback(env, body);
    const parts = data?.candidates?.[0]?.content?.parts || [];
    body.contents.push({ role: "model", parts });
    const calls = parts.filter((p) => p.functionCall).map((p) => p.functionCall);
    if (!calls.length) {
      const text = parts.map((p) => p.text || "").join("").trim();
      return { reply: text || "(réponse vide)", events, prUrl };
    }
    const responses = [];
    for (const call of calls) {
      const args = call.args || {};
      let result;
      try {
        switch (call.name) {
          case "list_files":
            result = await listFiles(env, args.path || "");
            break;
          case "read_file":
            result = await readFile(env, args.path);
            break;
          case "write_file":
            pending.set(args.path, { content: args.content });
            result = `préparé (en attente de commit) : ${args.path}`;
            break;
          case "delete_file":
            pending.set(args.path, { content: null });
            result = `suppression préparée : ${args.path}`;
            break;
          case "commit_and_pr": {
            if (!pending.size) throw new Error("aucune modification préparée");
            const repo = await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}`);
            const base = repo.default_branch;
            const baseSha = (await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/git/ref/heads/${base}`)).object.sha;
            const branch = `agent/${Date.now().toString(36)}`;
            await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/git/refs`, {
              method: "POST",
              body: { ref: `refs/heads/${branch}`, sha: baseSha },
            });
            for (const [path, item] of pending) {
              const existing = await tryReadFile(env, path);
              const payload = {
                message: args.title,
                branch,
                ...(item.content === null
                  ? { sha: existing && (await gh(env, repoPath(env, path))).sha }
                  : { content: b64encode(item.content), ...(existing ? { sha: (await gh(env, repoPath(env, path))).sha } : {}) }),
              };
              if (item.content === null && !existing) continue;
              await gh(env, repoPath(env, path), {
                method: item.content === null ? "DELETE" : "PUT",
                body: payload,
              });
              events.push(item.content === null ? `supprimé : ${path}` : `écrit : ${path}`);
            }
            const pr = await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/pulls`, {
              method: "POST",
              body: { title: args.title, head: branch, base, body: args.body },
            });
            prUrl = pr.html_url;
            pending.clear();
            result = `pull request créée : ${prUrl}`;
            break;
          }
          case "dispatch_workflow":
            await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/actions/workflows/${args.workflow_file}/dispatches`, {
              method: "POST",
              body: { ref: args.ref || "main", inputs: args.inputs || {} },
            });
            result = `workflow ${args.workflow_file} déclenché sur ${args.ref || "main"}`;
            break;
          default:
            throw new Error(`outil inconnu : ${call.name}`);
        }
      } catch (e) {
        result = `ERREUR : ${e.message}`;
      }
      events.push(`${call.name} → ${String(result).slice(0, 200)}`);
      responses.push({ functionResponse: { name: call.name, response: { result: String(result).slice(0, 60000) } } });
    }
    body.contents.push({ role: "user", parts: responses });
  }
  return {
    reply: "J'ai atteint la limite d'étapes pour ce tour. Le travail préparé est en attente : reformulez ou dites « continue » pour que je fasse la pull request.",
    events,
    prUrl,
  };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/chat" && request.method === "POST") {
      if (env.ACCESS_CODE) {
        const provided = request.headers.get("x-access-code");
        if (provided !== env.ACCESS_CODE) return json({ error: "code d'accès invalide" }, 401);
      }
      try {
        const { messages = [] } = await request.json();
        if (!messages.length || !messages[messages.length - 1].text?.trim()) {
          return json({ error: "message vide" }, 400);
        }
        const result = await runAgent(env, messages);
        return json(result);
      } catch (e) {
        return json({ error: e.message }, 500);
      }
    }
    if (url.pathname === "/" || url.pathname === "/index.html") {
      const html = HTML_PAGE.replace("__REQUIRES_CODE__", env.ACCESS_CODE ? "true" : "false");
      return new Response(html, { headers: { "content-type": "text/html; charset=utf-8" } });
    }
    return new Response("Not found", { status: 404 });
  },
};

const HTML_PAGE = `<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Workplace — Atelier IA</title>
<style>
  :root{--bg:#141311;--panel:#1d1b18;--line:#332f2a;--ink:#e9e2d0;--muted:#8a8172;--accent:#a8863a;--user:#2a2620}
  *{box-sizing:border-box;margin:0}
  body{font-family:system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--ink);height:100vh;display:flex;flex-direction:column}
  header{padding:14px 22px;border-bottom:1px solid var(--line);display:flex;align-items:baseline;gap:12px}
  header h1{font-size:17px;font-weight:600}
  header span{color:var(--muted);font-size:12px}
  #chat{flex:1;overflow-y:auto;padding:22px;display:flex;flex-direction:column;gap:14px;max-width:860px;width:100%;margin:0 auto}
  .msg{max-width:85%;padding:12px 16px;border-radius:12px;line-height:1.55;white-space:pre-wrap;font-size:14.5px}
  .msg.user{align-self:flex-end;background:var(--user);border:1px solid var(--line)}
  .msg.model{align-self:flex-start;background:var(--panel);border:1px solid var(--line)}
  .msg .events{margin-top:10px;padding-top:8px;border-top:1px dashed var(--line);color:var(--muted);font-size:12px;font-family:ui-monospace,monospace}
  .msg a{color:var(--accent)}
  form{display:flex;gap:10px;padding:14px 22px;border-top:1px solid var(--line);max-width:860px;width:100%;margin:0 auto}
  input{flex:1;padding:12px 16px;border-radius:10px;border:1px solid var(--line);background:var(--panel);color:var(--ink);font-size:14.5px}
  button{padding:12px 20px;border-radius:10px;border:none;background:var(--accent);color:#141311;font-weight:600;cursor:pointer}
  button:disabled{opacity:.5;cursor:wait}
  .code{display:flex;gap:8px;align-items:center;padding:14px 22px;border-bottom:1px solid var(--line);color:var(--muted);font-size:13px;max-width:860px;margin:0 auto;width:100%}
  .code input{max-width:220px}
  #status{color:var(--muted);font-size:12.5px;padding:0 22px 6px;max-width:860px;margin:0 auto;width:100%}
</style>
</head>
<body>
<header><h1>Workplace</h1><span>atelier IA — décrivez ce qu'il faut construire, l'agent modifie le dépôt</span></header>
<div class="code" id="codeRow" style="display:none"><label>Code d'accès :</label><input id="accessCode" type="password"><button type="button" onclick="saveCode()">OK</button></div>
<div id="chat"></div>
<div id="status"></div>
<form id="form"><input id="input" placeholder="Décrivez le travail à faire dans le dépôt…" autocomplete="off"><button id="send">Envoyer</button></form>
<script>
const chat = document.getElementById('chat');
const status = document.getElementById('status');
let history = [];
const REQUIRES_CODE = '__REQUIRES_CODE__' === 'true';
if (REQUIRES_CODE) document.getElementById('codeRow').style.display = 'flex';
function saveCode(){ localStorage.setItem('wp_code', document.getElementById('accessCode').value); document.getElementById('codeRow').style.display='none'; }
function addMsg(role, text, events, prUrl){
  const div = document.createElement('div');
  div.className = 'msg ' + role;
  div.textContent = text;
  if (events && events.length){
    const ev = document.createElement('div');
    ev.className = 'events';
    ev.textContent = events.join('\\n');
    div.appendChild(ev);
  }
  if (prUrl){
    const a = document.createElement('a');
    a.href = prUrl; a.target = '_blank';
    a.textContent = '→ Voir la pull request';
    const p = document.createElement('div');
    p.appendChild(a);
    div.appendChild(p);
  }
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
}
document.getElementById('form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const input = document.getElementById('input');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  addMsg('user', text);
  history.push({role:'user', text});
  const send = document.getElementById('send');
  send.disabled = true;
  status.textContent = "L'agent travaille (lecture du dépôt, modifications, pull request)… cela peut prendre une à trois minutes.";
  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: {'content-type':'application/json', ...(localStorage.getItem('wp_code') ? {'x-access-code': localStorage.getItem('wp_code')} : {})},
      body: JSON.stringify({messages: history})
    });
    if (res.status === 401){
      document.getElementById('codeRow').style.display = 'flex';
      history.pop();
      addMsg('model', "Code d'accès requis ou invalide : entrez-le dans le champ en haut, puis renvoyez votre message.");
      status.textContent = '';
      send.disabled = false;
      return;
    }
    const data = await res.json();
    if (data.error){ addMsg('model', 'Erreur : ' + data.error); }
    else {
      addMsg('model', data.reply, data.events, data.prUrl);
      history.push({role:'model', text: data.reply});
    }
  } catch (err){
    addMsg('model', 'Erreur réseau : ' + err.message);
  }
  status.textContent = '';
  send.disabled = false;
  input.focus();
});
</script>
</body>
</html>`;

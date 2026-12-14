const MODEL_DEFAULT = "gemini-3.5-flash";
const MODEL_FALLBACK = "gemini-3.1-pro-preview";
const MODEL_LAST_RESORT = "gemini-3.5-flash-lite";
const MAX_ITERATIONS = 8;
const RETRYABLE = new Set([429, 500, 502, 503, 504, 522, 524, 529]);
const pending = new Map();

function pending_write(path, content) {
  pending.set(path, { content });
}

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
    description: "Prépare la création ou la modification d'un fichier (texte). La modification n'est appliquée qu'au moment de commit_and_pr.",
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
    name: "view_image",
    description: "Affiche une image du dépôt (max ~1 Mo, ex : sorties/mon-projet/capture.png) pour que tu la regardes réellement. À utiliser après un rendu pour évaluer visuellement le résultat avant de conclure.",
    parameters: { type: "object", properties: { path: { type: "string", description: "Chemin de l'image dans le dépôt" } }, required: ["path"] },
  },
  {
    name: "merge_pr",
    description: "Fusionne ta propre pull request, UNIQUEMENT si le projet concerné a auto_merge:true dans projets/<slug>/projet.json et si la PR ne touche que ce projet et ses sorties. Déclenche ensuite le workflow du projet sauf si run_after est false.",
    parameters: {
      type: "object",
      properties: {
        number: { type: "number", description: "Numéro de la pull request" },
        slug: { type: "string", description: "Nom du projet (dossier sous projets/)" },
        run_after: { type: "boolean", description: "Déclencher run-project.yml après fusion (true par défaut)" },
      },
      required: ["number", "slug"],
    },
  },
  {
    name: "dispatch_workflow",
    description: "Déclenche manuellement un workflow GitHub Actions du dépôt (utile pour tester un projet après fusion de la PR).",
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

async function geminiStream(env, model, body, apiKey) {
  const res = await fetch(
    `https://generativelanguage.googleapis.com/v1beta/models/${model}:streamGenerateContent?alt=sse`,
    {
      method: "POST",
      headers: { "content-type": "application/json", "x-goog-api-key": apiKey },
      body: JSON.stringify(body),
    }
  );
  if (!res.ok) {
    const detail = (await res.text()).slice(0, 300);
    throw Object.assign(new Error(`Gemini ${res.status} : ${detail}`), { status: res.status });
  }
  return res;
}

async function callModel(env, body, send) {
  const models = [...new Set([env.MODEL || MODEL_DEFAULT, env.MODEL_FALLBACK || MODEL_FALLBACK, MODEL_LAST_RESORT])];
  const keys = env.GEMINI_API_KEY.split(",").map((k) => k.trim()).filter(Boolean);
  let lastError = null;
  for (const model of models) {
    for (const key of keys) {
      for (let attempt = 1; attempt <= 2; attempt++) {
        try {
          send({ type: "status", text: `réflexion avec ${model}…` });
          return await geminiStream(env, model, body, key);
        } catch (e) {
          lastError = e;
          if (e.status === 429 && keys.length > 1) {
            send({ type: "status", text: "quota épuisé sur une clé, essai avec la clé suivante…" });
            break;
          }
          send({ type: "status", text: `${model} indisponible (${e.status || "?"}), nouvelle tentative…` });
          if (!RETRYABLE.has(e.status)) throw e;
          await new Promise((r) => setTimeout(r, 1500 * attempt));
        }
      }
    }
  }
  throw lastError;
}

async function* sseData(res) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let index;
    while ((index = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      for (const line of block.split("\n")) {
        if (line.startsWith("data:")) yield line.slice(5).trim();
      }
    }
  }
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

## Façon de penser (ton texte est diffusé en direct à l'utilisateur)
1. COMMENCE TOUJOURS par reformuler ce que tu as compris de la demande en une ou deux phrases
   (« Ce que je comprends : … »), puis annonce ton plan en 2-4 étapes courtes.
2. Si un point est ambigu, incomplet ou a plusieurs interprétations possibles (format attendu,
   périmètre, technologies, quantité), POSE TA QUESTION et arrête-toi là : n'utilise aucun outil
   tant que l'utilisateur n'a pas précisé. Mieux vaut une question qu'un travail raté.
3. Quand c'est clair, agis étape par étape : annonce brièvement chaque étape avant d'appeler
   l'outil correspondant (« je regarde la structure… », « je lis le document… », « j'écris le fichier… »).
4. Termine par un résumé de ce qui a été fait, ou de ce qui t'attend.

## Règles absolues
- Toute modification passe par write_file / delete_file puis commit_and_pr (une pull request). Jamais de promesse de changement direct sur main.
- Liste et lis avant d'écrire : comprends toujours la structure et le contenu existants avant de modifier.
- Économie d'actions : au maximum UNE commande list_files par dossier et par tour. Après la première
  exploration, enchaîne directement read_file et write_file sans relister — les répétitions sont un défaut.
- Réponds toujours en français, de façon concise et lisible.
- Les documents fournis par l'utilisateur sont dans le dossier inbox/. Analyse-les avant de construire.
- Garde les fichiers petits et lisibles. Un projet = un dossier sous projets/ avec au minimum un README.md et un point d'entrée.
- Tu ne peux pas exécuter de code : pour tester, propose à l'utilisateur de fusionner la PR puis déclenche run-project.yml si demandé.`;
}

async function runAgent(env, history, send) {
  const agents = await tryReadFile(env, "AGENTS.md");
  const tree = await listFiles(env, "");
  const system = buildSystemPrompt(env, agents, tree);

  const contents = history.slice(-20).map((m) => ({
    role: m.role === "model" ? "model" : "user",
    parts: [{ text: m.text }],
  }));

  const body = {
    contents,
    systemInstruction: { parts: [{ text: system }] },
    tools: [{ functionDeclarations: TOOL_DECLARATIONS }],
    generationConfig: { temperature: 0.4, maxOutputTokens: 32768 },
  };

  let prUrl = null;
  for (let iteration = 0; iteration < MAX_ITERATIONS; iteration++) {
    const res = await callModel(env, body, send);
    const collected = [];
    let text = "";
    for await (const data of sseData(res)) {
      let chunk;
      try {
        chunk = JSON.parse(data);
      } catch (e) {
        continue;
      }
      const parts = chunk?.candidates?.[0]?.content?.parts || [];
      for (const part of parts) {
        collected.push(part);
        if (part.text) {
          text += part.text;
          send({ type: "text", text: part.text });
        }
      }
    }
    body.contents.push({ role: "model", parts: collected });
    const calls = collected.filter((p) => p.functionCall).map((p) => p.functionCall);
    if (!collected.length) {
      send({ type: "error", error: "le modèle a renvoyé une réponse vide (réessayez, ou vérifiez le nom du modèle dans les variables)" });
      return;
    }
    if (!calls.length) {
      send({ type: "done", prUrl });
      return;
    }
    const responses = [];
    let imageAttachment = null;
    for (const call of calls) {
      const args = call.args || {};
      send({ type: "tool", name: call.name, detail: call.name === "write_file" || call.name === "delete_file" ? args.path : call.name === "commit_and_pr" ? args.title : args.path || "" });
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
            pending_write(args.path, args.content);
            result = `préparé (en attente de commit) : ${args.path}`;
            break;
          case "delete_file":
            pending_write(args.path, null);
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
              if (item.content === null && !existing) continue;
              const current = existing ? (await gh(env, repoPath(env, path))).sha : null;
              await gh(env, repoPath(env, path), {
                method: item.content === null ? "DELETE" : "PUT",
                body: {
                  message: args.title,
                  branch,
                  ...(item.content === null
                    ? { sha: current }
                    : { content: b64encode(item.content), ...(current ? { sha: current } : {}) }),
                },
              });
              send({
                type: "applied",
                text: item.content === null ? `supprimé : ${path}` : `écrit : ${path}`,
                url: `https://github.com/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/blob/${branch}/${path.split("/").map(encodeURIComponent).join("/")}`,
              });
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
          case "view_image": {
            const data = await gh(env, repoPath(env, args.path));
            const ext = args.path.toLowerCase().split(".").pop();
            const mimes = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp", gif: "image/gif" };
            if (!mimes[ext]) throw new Error("format non géré : " + ext);
            imageAttachment = { mimeType: mimes[ext], data: data.content.replace(/\n/g, "") };
            result = "image chargée, elle vous est montrée dans le message suivant : " + args.path;
            break;
          }
          case "merge_pr": {
            const slug = String(args.slug || "").replace(/[^a-zA-Z0-9._-]/g, "");
            if (!slug) throw new Error("slug de projet manquant");
            const config = JSON.parse(await readFile(env, "projets/" + slug + "/projet.json"));
            if (!config.auto_merge) throw new Error("auto_merge est false (ou absent) pour ce projet : fusion manuelle requise, attendez la validation de l'utilisateur");
            const files = await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/pulls/${args.number}/files?per_page=100`);
            const allowed = ["projets/" + slug + "/", "sorties/" + slug + "/"];
            const outside = files.map((f) => f.filename).filter((f) => !allowed.some((p) => f.startsWith(p)));
            if (outside.length) throw new Error("la PR touche des fichiers hors du projet " + slug + " : " + outside.join(", "));
            await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/pulls/${args.number}/merge`, {
              method: "PUT",
              body: { merge_method: "merge" },
            });
            result = `PR #${args.number} fusionnée (auto_merge du projet ${slug})`;
            if (args.run_after !== false) {
              await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/actions/workflows/run-project.yml/dispatches`, {
                method: "POST",
                body: { ref: "main", inputs: { project: "projets/" + slug } },
              });
              result += " ; workflow run-project.yml déclenché";
            }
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
      send({ type: "tool_result", name: call.name, text: String(result).slice(0, 300) });
      responses.push({ functionResponse: { name: call.name, response: { result: String(result).slice(0, 60000) } } });
      if (imageAttachment) {
        responses.push({ inlineData: imageAttachment });
        send({ type: "applied", text: "image vue : " + (args.path || "") });
        imageAttachment = null;
      }
    }
    body.contents.push({ role: "user", parts: responses });
  }
  send({ type: "done", prUrl });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/chat" && request.method === "POST") {
      if (env.ACCESS_CODE) {
        const provided = request.headers.get("x-access-code");
        if (provided !== env.ACCESS_CODE) return json({ error: "code d'accès invalide" }, 401);
      }
      let messages = [];
      try {
        ({ messages = [] } = await request.json());
      } catch (e) {
        return json({ error: "requête invalide" }, 400);
      }
      if (!messages.length || !messages[messages.length - 1].text?.trim()) {
        return json({ error: "message vide" }, 400);
      }
      const stream = new TransformStream();
      const writer = stream.writable.getWriter();
      const encoder = new TextEncoder();
      const send = (event) => writer.write(encoder.encode(`data: ${JSON.stringify(event)}\n\n`)).catch(() => {});
      const heartbeat = setInterval(() => writer.write(encoder.encode(": ping\n\n")).catch(() => {}), 15000);
      (async () => {
        try {
          await runAgent(env, messages, send);
        } catch (e) {
          let message = e.message;
          if (/429|quota/i.test(message)) {
            message = "Tous les quotas Gemini du jour sont épuisés (le tchat et le bot des plantes partagent la même clé). "
              + "Ils se rechargent à minuit, heure du Pacifique. Les modifications préparées juste avant l'arrêt sont perdues : "
              + "renvoyez votre demande une fois les quotas rechargés.";
          }
          await send({ type: "error", error: message });
        } finally {
          clearInterval(heartbeat);
          await writer.close().catch(() => {});
        }
      })();
      return new Response(stream.readable, {
        headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
      });
    }
    if (url.pathname === "/api/upload" && request.method === "POST") {
      if (env.ACCESS_CODE) {
        const provided = request.headers.get("x-access-code");
        if (provided !== env.ACCESS_CODE) return json({ error: "code d'accès invalide" }, 401);
      }
      try {
        const { name, content } = await request.json();
        if (!name || !content) return json({ error: "nom ou contenu manquant" }, 400);
        const safe = name.split(/[\\/]/).pop().replace(/[^\w.\- ()]/g, "_").slice(0, 120);
        if (!safe) return json({ error: "nom de fichier invalide" }, 400);
        const repo = await gh(env, `/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}`);
        const path = "inbox/" + safe;
        const body = { message: "inbox : ajout de " + safe, branch: repo.default_branch, content };
        if (await tryReadFile(env, path)) {
          body.sha = (await gh(env, repoPath(env, path))).sha;
        }
        await gh(env, repoPath(env, path), { method: "PUT", body });
        return json({ ok: true, path });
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

const json = (data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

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
  .events{margin-top:10px;padding-top:8px;border-top:1px dashed var(--line);color:var(--muted);font-size:12px;font-family:ui-monospace,monospace}
  .msg a{color:var(--accent)}
  form{display:flex;gap:10px;padding:14px 22px;border-top:1px solid var(--line);max-width:860px;width:100%;margin:0 auto}
  input{flex:1;padding:12px 16px;border-radius:10px;border:1px solid var(--line);background:var(--panel);color:var(--ink);font-size:14.5px}
  button{padding:12px 20px;border-radius:10px;border:none;background:var(--accent);color:#141311;font-weight:600;cursor:pointer}
  button:disabled{opacity:.5;cursor:wait}
  .code{display:flex;gap:8px;align-items:center;padding:14px 22px;border-bottom:1px solid var(--line);color:var(--muted);font-size:13px;max-width:860px;margin:0 auto;width:100%}
  .code input{max-width:220px}
  #status{color:var(--muted);font-size:12.5px;padding:0 22px 6px;max-width:860px;margin:0 auto;width:100%;min-height:18px}
  .links{margin-top:8px;display:flex;flex-direction:column;gap:4px}
  .links a{color:var(--accent);font-size:13px;text-decoration:none}
  .links a:hover{text-decoration:underline}
  #chat.drag{outline:2px dashed var(--accent);outline-offset:-10px}
  #attach{background:var(--panel);color:var(--ink);border:1px solid var(--line)}
</style>
</head>
<body>
<header><h1>Workplace</h1><span>l'agent reformule, pose ses questions, puis modifie le dépôt — tout est visible en direct</span></header>
<div class="code" id="codeRow" style="display:none"><label>Code d'accès :</label><input id="accessCode" type="password"><button type="button" onclick="saveCode()">OK</button></div>
<div id="chat"></div>
<div id="status"></div>
<form id="form"><input id="input" placeholder="Décrivez le travail à faire dans le dépôt…" autocomplete="off"><button type="button" id="attach" title="Déposer un document dans inbox/">📎</button><input id="file" type="file" multiple style="display:none"><button id="send">Envoyer</button></form>
<script>
const chat = document.getElementById('chat');
const status = document.getElementById('status');
let history = [];
const REQUIRES_CODE = '__REQUIRES_CODE__' === 'true';
if (REQUIRES_CODE) document.getElementById('codeRow').style.display = 'flex';
function saveCode(){ localStorage.setItem('wp_code', document.getElementById('accessCode').value); document.getElementById('codeRow').style.display='none'; }
let current = null;
function newBubble(role){
  const div = document.createElement('div');
  div.className = 'msg ' + role;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}
function addMsg(role, text){
  const div = newBubble(role);
  div.textContent = text;
  chat.scrollTop = chat.scrollHeight;
}
function appendText(div, text){
  div.textContent += text;
  chat.scrollTop = chat.scrollHeight;
}
function addEvents(div, lines){
  let ev = div.querySelector('.events');
  if (!ev){ ev = document.createElement('div'); ev.className = 'events'; div.appendChild(ev); }
  ev.textContent = lines.join('\\n');
  chat.scrollTop = chat.scrollHeight;
}
function addLink(div, url){
  const a = document.createElement('a');
  a.href = url; a.target = '_blank';
  a.textContent = '→ Voir la pull request';
  const p = document.createElement('div');
  p.appendChild(a);
  div.appendChild(p);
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
  status.textContent = "L'agent réfléchit — vous verrez sa réflexion s'afficher ici.";
  current = newBubble('model');
  const toolLines = [];
  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: {'content-type':'application/json', ...(localStorage.getItem('wp_code') ? {'x-access-code': localStorage.getItem('wp_code')} : {})},
      body: JSON.stringify({messages: history})
    });
    if (res.status === 401){
      document.getElementById('codeRow').style.display = 'flex';
      history.pop();
      current.remove();
      addMsg('model', "Code d'accès requis ou invalide : entrez-le dans le champ en haut, puis renvoyez votre message.");
      return;
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let replyText = '';
    let prUrl = null;
    while (true){
      const {done, value} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream:true}).replace(/\\r\\n/g, '\\n');
      let index;
      while ((index = buffer.indexOf('\\n\\n')) >= 0){
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        for (const line of block.split('\\n')){
          if (!line.startsWith('data:')) continue;
          let evt;
          try { evt = JSON.parse(line.slice(5)); } catch(err){ continue; }
          if (evt.type === 'text'){ replyText += evt.text; appendText(current, evt.text); status.textContent = ''; }
          else if (evt.type === 'status'){ status.textContent = evt.text; }
          else if (evt.type === 'tool'){ toolLines.push('⚙ ' + evt.name + (evt.detail ? ' — ' + evt.detail : '')); addEvents(current, toolLines); status.textContent = "action en cours…"; }
          else if (evt.type === 'tool_result'){ toolLines.push('  ' + evt.text); addEvents(current, toolLines); }
          else if (evt.type === 'applied'){
            toolLines.push('✓ ' + evt.text);
            addEvents(current, toolLines);
            if (evt.url){
              const links = document.createElement('div');
              links.className = 'links';
              const see = document.createElement('a');
              see.href = evt.url; see.target = '_blank';
              see.textContent = '👁 voir sur GitHub — ' + evt.text.replace('écrit : ', '');
              const dl = document.createElement('a');
              dl.href = evt.url.replace('/blob/', '/raw/');
              dl.setAttribute('download', '');
              dl.textContent = '⬇ télécharger le fichier';
              links.appendChild(see);
              links.appendChild(dl);
              current.appendChild(links);
              chat.scrollTop = chat.scrollHeight;
            }
          }
          else if (evt.type === 'done'){ prUrl = evt.prUrl; }
          else if (evt.type === 'error'){ appendText(current, (replyText ? '\\n\\n' : '') + 'Erreur : ' + evt.error); }
        }
      }
    }
    if (prUrl) addLink(current, prUrl);
    if (replyText) history.push({role:'model', text: replyText});
  } catch (err){
    appendText(current, '\\nErreur réseau : ' + err.message);
  }
  status.textContent = '';
  send.disabled = false;
  current = null;
  input.focus();
});
async function uploadFiles(files){
  for (const f of files){
    if (f.size > 15 * 1024 * 1024){ addMsg('model', 'Fichier trop volumineux (max 15 Mo) : ' + f.name); continue; }
    status.textContent = 'Dépôt de ' + f.name + ' dans inbox/…';
    try {
      const dataUrl = await new Promise((ok, ko) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = ko; r.readAsDataURL(f); });
      const res = await fetch('/api/upload', {
        method: 'POST',
        headers: {'content-type':'application/json', ...(localStorage.getItem('wp_code') ? {'x-access-code': localStorage.getItem('wp_code')} : {})},
        body: JSON.stringify({ name: f.name, content: dataUrl.slice(dataUrl.indexOf(',') + 1) })
      });
      const data = await res.json();
      if (data.error) addMsg('model', 'Erreur de dépôt : ' + data.error);
      else addMsg("user", "📎 " + data.path + " déposé dans le dépôt — dites maintenant à l'agent ce qu'il doit en faire.");
    } catch (err){
      addMsg('model', 'Erreur réseau pendant le dépôt : ' + err.message);
    }
  }
  status.textContent = '';
}
document.getElementById('attach').addEventListener('click', () => document.getElementById('file').click());
document.getElementById('file').addEventListener('change', (e) => { uploadFiles([...e.target.files]); e.target.value = ''; });
chat.addEventListener('dragover', (e) => { e.preventDefault(); chat.classList.add('drag'); });
chat.addEventListener('dragleave', () => chat.classList.remove('drag'));
chat.addEventListener('drop', (e) => { e.preventDefault(); chat.classList.remove('drag'); uploadFiles([...e.dataTransfer.files]); });
</script>
</body>
</html>`;

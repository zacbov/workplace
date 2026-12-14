const fs = require("fs");
const path = require("path");
const { spawn } = require("child_process");
const { chromium } = require("playwright");

const project = process.argv[2];
if (!project || !fs.existsSync(project)) {
  console.error("Projet inconnu : " + project);
  process.exit(1);
}

const slug = path.basename(project);
const outDir = path.join("sorties", slug);
fs.mkdirSync(outDir, { recursive: true });

(async () => {
  const entry = fs.existsSync(path.join(project, "index.html"))
    ? "index.html"
    : fs.readdirSync(project).find((f) => f.endsWith(".html"));
  if (!entry) {
    console.error("Aucun fichier HTML à rendre dans " + project);
    process.exit(1);
  }

  const server = spawn("python3", ["-m", "http.server", "8123", "--directory", project], { stdio: "ignore" });
  await new Promise((r) => setTimeout(r, 1500));

  const browser = await chromium.launch({
    args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-sandbox"],
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
    page.on("console", (msg) => console.log("[page] " + msg.text()));
    page.on("pageerror", (err) => console.log("[erreur page] " + err.message));
    await page.goto(`http://localhost:8123/${entry}`, { waitUntil: "load", timeout: 30000 });
    await page.waitForTimeout(5000);
    const out = path.join(outDir, "capture.png");
    await page.screenshot({ path: out });
    console.log("capture écrite : " + out);
  } finally {
    await browser.close();
    server.kill();
  }
})();

// UI smoke test. Uses an existing browser and Playwright. No installs or account.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const assert = require("node:assert/strict");

async function main() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "tw-ui-"));
  const base = process.env.TW_APP_ROOT || path.resolve(__dirname, "..");
  const fakeGoogle = process.argv.includes("--fake-google");
  const portable = fs.existsSync(path.join(base, "CONTENTS.json"));
  const launcher = fakeGoogle ? path.join(__dirname,"browser_host.py") : "run.py";
  const command = portable ? (fakeGoogle ?
    [path.join(base, "engine/python/bin/python3.13"), "-I", "-B", "-S", launcher] :
    [path.join(base, "Start.command"), "--no-open"])
    : [process.env.PYTHON || "python3", "-I", "-B", launcher];
  if (portable && !fakeGoogle && process.env.TW_TEST_INTEL)
    command.unshift("/usr/bin/arch","-x86_64","/bin/sh");
  if (portable && process.env.TW_TEST_SANDBOX)
    command.unshift("/usr/bin/sandbox-exec", "-p", process.env.TW_TEST_SANDBOX);
  const server = spawn(command[0], command.slice(1), {
    cwd:base, env:{HOME:tmp, PATH:portable ? "/usr/bin:/bin" : process.env.PATH}, stdio:["ignore", "pipe", "inherit"],
  });
  let browser;
  try {
    const [line] = await Promise.race([once(server.stdout, "data"), once(server,"exit").then(() => {
      throw new Error("Local test host exited before startup");
    })]);
    const url = line.toString().split("\n")[1];
    assert.match(url, /^http:\/\/127.0.0.1:\d+\/#/);
    browser = await chromium.launch({ executablePath: process.env.CHROME, headless:true,
      args:["--disable-background-networking", "--disable-sync", "--no-first-run"] });
    const context = await browser.newContext({viewport:{width:1280, height:820}, colorScheme:"light"});
    const errors = [];
    await context.route("**/*", route => {
      if (new URL(route.request().url()).origin === new URL(url).origin) return route.continue();
      errors.push("External request");
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    page.on("pageerror", e => errors.push(e.message));
    page.on("console", m => { if (m.type() === "error") errors.push(m.text()); });
    const shot = async name => {
      if (process.env.SHOTS) await page.screenshot({animations:"disabled", path:path.join(process.env.SHOTS, name+".png")});
    };
    const click = s => page.locator(s).click();
    const wait = s => page.locator(s).waitFor({state:"visible"});
    await page.goto(url);
    await page.waitForFunction(() => !document.querySelector("#prompt").disabled ||
      Boolean(document.querySelector("#notice").innerText), null, { timeout: 90000 });
    assert.equal(await page.locator("#notice").innerText(), "");
    assert.equal(new URL(page.url()).hash, "");
    if (fakeGoogle) {
      await click("#model");
      if (portable) {
        assert.match(await page.locator("#piLabel").innerText(), /Profile browser-test/);
        assert.match(await page.locator("#providerCommand").textContent(), /Start.command --profile browser-test/);
      }
      await page.fill("#search", "student-ft");
      await click("#modelList button");
      assert.match(await page.locator("#modelLabel").innerText(),/lab-local/);
      await click("#workspace");
      await page.selectOption("#services select[name=tasks]","read");
      await click("#scopeInfo summary");
      assert.match(await page.locator("#scopeText").innerText(), /tasks.readonly/);
      await shot("scopes");
      await click("#connect");
      await wait("#signIn");
      // Never follow the external redirect. Simulate only the local callback.
      const origin = new URL(url).origin;
      const ticket = await page.locator("#signIn").getAttribute("href");
      assert.match(ticket, /^\/authorize\/[a-zA-Z0-9_-]+$/);
      const consent = await context.request.get(origin + ticket,{maxRedirects:0});
      assert.equal(consent.status(), 303);
      const state = new URL(consent.headers().location).searchParams.get("state");
      assert.ok(state);
      const response = await context.request.get(origin + "/?code=fake-only&state=" + state,
        {maxRedirects:0});
      assert.equal(response.status(), 303);
      await wait("#access button");
      await click("#access button");
      await wait("#confirm[open]");
      assert.match(await page.locator("#confirmText").innerText(), /list_task_lists/);
      await click("#allow");
      await wait("#access .success");
      await shot("authorized");
      await click("#useLive");
      await wait("body.live");
      await page.fill("#prompt","Show my tasks");
      await click("#send");
      await wait("#confirm[open]");
      assert.match(await page.locator("#confirmText").innerText(), /provider/);
      await click("#allow");
      await page.getByRole("heading",{name:"Live tool request"}).waitFor();
      await shot("approve");
      await click("#allow");
      await page.getByRole("heading",{name:"Google approval"}).waitFor();
      await shot("server-approval");
      assert.doesNotMatch(await page.locator("#confirm").innerText(), /ALLOW_TOOL_ALWAYS|opaque:/);
      await click("#allow");
      await wait(".judge");
      assert.match(await page.locator(".answer").innerText(), /glass tiles/);
      await page.emulateMedia({ colorScheme:"dark" });
      await shot("live");
      await click(".judge button:last-child");
      await click("#history");
      await click("#inspect");
      assert.doesNotMatch(await page.locator("#preview pre").innerText(), /glass tiles|PRIVATE|Show my tasks/);
      await page.keyboard.press("Escape");
      await click("#workspace");
      await click("#disconnect");
      await click("#allow");
      await wait("#welcome");
      assert.equal(await page.locator("#workspaceLabel").innerText(),"Mock workspace");
      assert.deepEqual(errors, []);
      console.log("Browser live path passed against fake OAuth, MCP and model");
      return;
    }
    await shot("open");
    // No external network or inference. Only Pi's offline registry sees the
    // temporary OpenRouter profile. The value below is synthetic.
    await click("#setupLink");
    await wait("#routerKey");
    assert.equal(await page.locator("#routerKey").getAttribute("type"), "password");
    await page.fill("#routerKey", "not valid");
    await click("#useKey");
    await wait("#routerFeedback.error");
    assert.equal(await page.inputValue("#routerKey"), "");
    await page.fill("#routerKey", "fictional-browser-marker");
    await page.locator("#routerKey").press("Enter");
    await wait("#forgetKey");
    assert.equal(await page.inputValue("#routerKey"), "");
    assert.doesNotMatch(await page.locator("body").innerText(), /fictional-browser-marker/);
    await page.fill("#search", "muse-glimmer");
    await page.getByRole("button", { name:"meta/muse-glimmer-30b openrouter", exact:true }).click();
    assert.match(await page.locator("#modelLabel").innerText(), /openrouter/);
    await click("#model");
    await click("#forgetKey");
    await wait("#routerSetup");
    assert.equal(await page.locator("#modelList button").count(), 1);
    await page.keyboard.press("Escape");
    await click("#model");
    await wait("#modelList button");
    if (portable) {
      assert.match(await page.locator("#piLabel").innerText(), /Fresh profile/);
      assert.match(await page.locator("#providerCommand").textContent(), /Start.command/);
    }
    await shot("picker");
    await page.keyboard.press("Escape");
    await click("#examples button:first-child");
    await click("#send");
    await wait(".judge");
    assert.match(await page.locator(".answer").first().textContent(), /kiln shelf/);
    await shot("chat");
    await click(".judge button:first-of-type");
    await click("#history");
    await page.selectOption("#denominator","decided");
    assert.match(await page.locator("#summary").innerText(), /100%/);
    await shot("results");
    await click("#inspect");
    assert.doesNotMatch(await page.locator("#preview pre").innerText(), /kiln|list my open tasks/i);
    await page.keyboard.press("Escape");
    await page.setViewportSize({width:380,height:760});
    await shot("phone-chat");
    await click("#new");
    await click("#allow");
    await wait("#welcome");
    await shot("phone");
    await click("#workspace");
    await shot("connection");
    assert.match(await page.locator("#googleHint").innerText(), /Desktop OAuth/);
    await page.keyboard.press("Escape");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),380);
    await page.setViewportSize({width:1100, height:800});
    await click("#history");
    await click("#comparison summary");
    await page.fill("#slots","3");
    await page.selectOption("#cellList select >> nth=0", {index:1});
    await shot("study");
    await click("#cellList .grid:first-child button");
    await wait("#prepared");
    await click("#examples button:nth-child(2)");
    await click("#send");
    await wait(".judge");
    await click(".judge button:nth-of-type(2)");
    await click("#history");
    await click("#inspect");
    const exported = JSON.parse(await page.locator("#preview pre").innerText());
    assert.equal(exported.attempts.length,2);
    assert.equal(exported.attempts[1].phase,"before");
    assert.equal(exported.attempts[1].role,"teacher");
    assert.equal(exported.attempts[1].judgment,"no");
    assert.equal(exported.attempts[1].slots,3);
    assert.doesNotMatch(JSON.stringify(exported), /kiln|calendar|Wheel throwing class/);

    // Exercise the complete manual comparison with one scripted task in each
    // cell. This checks the workflow without measuring or calling a real model.
    await click("#cellList .grid:first-child button");
    assert.match(await page.locator("#reviewError").innerText(), /comparison slot/);
    for (let i = 1; i < 4; i++) {
      const grid = page.locator("#cellList .grid").nth(i);
      await grid.locator("select").selectOption({index:1});
      await grid.locator("input").fill("revision-" + i);
      await grid.locator("button").click();
      await click("#allow");
      await wait("#welcome");
      await click("#examples button:nth-child(2)");
      await click("#send");
      await wait(".judge");
      if (i !== 3) await click(".judge button:nth-of-type(" + (i === 1 ? 1 : 3) + ")");
      await click("#history");
    }
    await page.selectOption("#denominator", "");
    await click("#inspect");
    const text = await page.locator("#preview pre").innerText();
    const report = JSON.parse(text);
    assert.equal(report.counts.length, 5);
    assert.equal(report.preview, null);
    assert.deepEqual(report.attempts.slice(1).map(r => [r.role,r.phase,r.judgment,r.revision]), [
      ["teacher","before","no",""], ["student","before","yes","revision-1"],
      ["teacher","after","unsure","revision-2"], ["student","after","unrated","revision-3"],
    ]);
    assert.doesNotMatch(text, /kiln|calendar|Wheel throwing class/);
    const download = page.waitForEvent("download");
    await click("#download");
    const file = await (await download).path();
    assert.equal(fs.readFileSync(file, "utf8"), text);
    await click("#clear");
    await click("#allow");
    await wait("#summary p");
    await page.locator("#upload").setInputFiles(file);
    await wait("#outcomes tbody tr:nth-child(5), #reviewError:not(:empty)");
    assert.equal(await page.locator("#reviewError").innerText(), "");
    await click("#inspect");
    assert.deepEqual(JSON.parse(await page.locator("#preview pre").innerText()), report);
    assert.deepEqual(errors, []);
    console.log("Browser smoke passed");
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      const exited = once(server,"exit");
      const timeout = setTimeout(() => server.kill("SIGINT"), 10000);
      server.kill("SIGINT");
      try { await exited; } finally { clearTimeout(timeout); }
    }
    fs.rmSync(tmp,{recursive:true, force:true});
  }
}

main().catch(e => { console.error(e.stack); process.exitCode = 1; });

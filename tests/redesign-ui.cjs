// Isolated browser fixtures: no production accounts, cookies or downloads.
const { chromium } = require("playwright");
const { default: AxeBuilder } = require("@axe-core/playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const root = path.resolve(__dirname, "..");
let checks = 0;
const check = (value, message) => {
  assert.ok(value, message);
  checks++;
};
(async () => {
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.PLAYWRIGHT_CHANNEL
      ? { channel: process.env.PLAYWRIGHT_CHANNEL }
      : {}),
  });
  try {
    const context = await browser.newContext({
      viewport: { width: 390, height: 844 },
      reducedMotion: "reduce",
    });
    const errors = [],
      posts = [];
    let admin = true,
      failHistory = false,
      failDownload = false, live = false, uncertain = false;
    const sample = {
      id: "job1",
      source: "youtube_video",
      mode: "video",
      status: "error",
      ts: 1789800000,
      pct: null,
      url: "https://youtube.com/watch?v=test",
      title: "A video <safe>",
    };
    const fields = [...fs.readFileSync(path.join(root, 'frontend/settings-fields.ts'), 'utf8')
      .matchAll(/key:\s*"([^"]+)"[\s\S]*?min:\s*(\d+)/g)].map(m=>({key:m[1],min:Number(m[2])}));
    const settings = {
      lang: "uk",
      whitelist: "0",
      notify_no_access: "0",
      cache: "1",
      engine_pref: "auto",
      titles_mode: "private",
      audio_too: "0",
      flags: {
        thumbnails: "1",
        verify_media: "1",
        verify_deep: "0",
        eng_cobalt: "1",
        eng_tikwm: "1",
        ytdlp_sleep: "0",
      },
      tunables: Object.fromEntries(fields.map((n) => [n.key, n.min])),
      cache_info: { entries: 12, max: 200 },
      cookies_info: { present: true, days: 21, updated: 1789800000 },
    };
    await context.addInitScript(() => {
      window.hostEvents = {};
      window.Telegram = {
        WebApp: {
          initData: "offline-test-only",
          colorScheme: "light",
          ready() {},
          expand() {},
          onEvent: (name, fn) => (window.hostEvents[name] = fn),
          offEvent() {},
          HapticFeedback: { selectionChanged() {} },
        },
      };
    });
    await context.route("**/*", async (route) => {
      const req = route.request(),
        u = new URL(req.url());
      if (u.hostname !== "sdp.test")
        return route.fulfill({ body: "", contentType: "text/plain" });
      if (u.pathname === "/")
        return route.fulfill({
          body: fs.readFileSync(path.join(root, "index.html"), "utf8"),
          contentType: "text/html",
        });
      if (u.pathname === "/assets/material.js")
        return route.fulfill({
          body: fs.readFileSync(path.join(root, "static/material.js"), "utf8"),
          contentType: "application/javascript",
        });
      check(
        req.headers()["x-telegram-init-data"] === "offline-test-only",
        "authenticated API request",
      );
      if (req.method() === "POST") {
        const body = req.postDataJSON();
        posts.push({ path: u.pathname, body });
        if(uncertain && u.pathname.endsWith('/retry') && !body.confirm_duplicate_risk)
          return route.fulfill({status:409,json:{ok:false,error:'confirm_duplicate_risk'}});
        if (failDownload && u.pathname === "/api/download")
          return route.fulfill({
            status: 403,
            json: { ok: false, error: "no_access" },
          });
        return route.fulfill({
          json: { ok: true, queued: 1, job_ids: ["queued1"], job_id: "retry1" },
        });
      }
      if (failHistory && u.pathname === "/api/history")
        return route.fulfill({
          status: 503,
          json: { ok: false, error: "unavailable" },
        });
      const data = {
        "/api/progress": { ok: true, admin, jobs: live ? [{...sample,id:'live1',status:'downloading',pct:42}] : [] },
        "/api/history": {
          ok: true,
          jobs: [sample],
          next_before: sample.ts,
          next_before_id: sample.id,
        },
        "/api/preview": {
          ok: true,
          info: { title: "A video <safe>", uploader: "Creator" },
        },
        "/api/settings": { ok: true, settings },
        "/api/services": {
          ok: true,
          services: [
            {
              id: "youtube",
              label: "YouTube",
              enabled: true,
              tier: "extended",
            },
          ],
        },
        "/api/access": {
          ok: true,
          access: [{ ident: "-1001", label: "Group <safe>" }],
        },
        "/api/stats": {
          ok: true,
          stats: {
            total: 5,
            ok: 4,
            fail: 1,
            by_source: [{ source: "youtube_video", c: 5 }],
            by_chat: [{ name: "Group", c: 5 }],
          },
        },
      }[u.pathname];
      return route.fulfill({
        status: data ? 200 : 404,
        json: data || { ok: false },
      });
    });
    const page = await context.newPage();
    page.on("pageerror", (e) => errors.push(e.message));
    await page.goto("http://sdp.test/");
    await page.waitForSelector("html[data-ready=true]");
    const nav = (name) =>
      page.getByRole("navigation").getByRole("button", { name, exact: true });
    check(
      (await page.getByRole("navigation").getByRole("button").count()) === 3,
      "three destinations",
    );
    await page.locator("#url").fill("https://youtu.be/test");
    await nav("Історія").click();
    // History loads over the network: wait for it instead of checking at once,
    // otherwise a slower machine (CI) sees an empty list.
    await page
      .getByText("A video <safe>", { exact: true })
      .waitFor({ state: "visible", timeout: 10000 })
      .catch(() => {});
    check(
      await page.getByText("A video <safe>", { exact: true }).isVisible(),
      "history renders safely" + (errors.length ? ": " + errors.join("; ") : ""),
    );
    await page.getByText("A video <safe>", { exact: true }).click();
    await Promise.all([
      page.waitForResponse((r) => r.url().endsWith("/retry")),
      page.getByRole("button", { name: "Повторити", exact: true }).click(),
    ]);
    await nav("Головна").click();
    check(
      (await page.locator("#url").inputValue()) === "https://youtu.be/test",
      "draft survives navigation",
    );
    await page.getByRole("button", { name: "MP3", exact: true }).click();
    await page.getByLabel("Бітрейт").waitFor({ timeout: 10000 }).catch(() => {});
    check(await page.getByLabel("Бітрейт").isVisible(), "audio controls only");
    await page.getByLabel("Бітрейт").selectOption("192");
    await page.locator("#go").click();
    await page.getByRole("status").filter({ hasText: "Додано" }).waitFor();
    check(
      (await nav("Головна").getAttribute("aria-current")) === "page",
      "submission does not navigate",
    );
    check(
      posts.find((p) => p.path === "/api/download").body.abr === 192,
      "numeric bitrate contract",
    );
    await page.locator("#url").fill("https://youtu.be/preserved");
    failDownload = true;
    await page.locator("#go").click();
    await page.getByRole("alert").waitFor();
    check(
      (await page.locator("#url").inputValue()) ===
        "https://youtu.be/preserved",
      "failed submit preserves draft",
    );
    failDownload = false;
    await nav("Налаштування").click();
    await page.getByText("Керування ботом · адміністратор").waitFor();
    await page.getByLabel("Тема", { exact: true }).selectOption("dark");
    check(
      (await page.locator("html").getAttribute("data-theme")) === "dark",
      "dark theme",
    );
    await page.getByLabel("Тема", { exact: true }).selectOption("auto");
    await page.evaluate(() => {
      Telegram.WebApp.colorScheme = "dark";
      hostEvents.themeChanged();
    });
    await page.waitForFunction(
      () => document.documentElement.dataset.theme === "dark",
    );
    check(
      (await page.locator("html").getAttribute("data-theme")) === "dark",
      "host automatic theme",
    );
    await page.getByLabel("Мова", { exact: true }).selectOption("en");
    check(
      (await page.locator("html").getAttribute("lang")) === "en",
      "English translation",
    );
    await page
      .getByText("Quality & behaviour", { exact: true })
      .count()
      .then(async (count) => {
        if (!count)
          await page.locator(".settings-group summary").first().click();
        else
          await page.getByText("Quality & behaviour", { exact: true }).click();
      });
    await page.locator("#t-max_height").fill("1080");
    await Promise.all([page.waitForResponse(
      (r) =>
        r.url().endsWith("/api/settings") && r.request().method() === "POST",
    ), page.getByRole("button", { name: "Save", exact: true }).click()]);
    check(
      posts.some(
        (p) => p.path === "/api/settings" && p.body.max_height === "1080",
      ),
      "settings save",
    );
    await page
      .locator(".settings-group")
      .filter({ has: page.locator("summary", { hasText: "Bot statistics" }) })
      .locator("summary")
      .click();
    await page.getByText("youtube_video", { exact: true }).waitFor();
    await page.getByLabel("Theme", { exact: true }).selectOption("light");
    for (const theme of ["light", "dark"]) {
      await page.getByLabel("Theme", { exact: true }).selectOption(theme);
      for (const width of [320, 390, 840, 1440]) {
        await page.setViewportSize({ width, height: 900 });
        for (const name of ["Home", "History", "Settings"]) {
          await nav(name).click();
          check(
            await page.evaluate(
              () => document.documentElement.scrollWidth <= innerWidth,
            ),
            "no horizontal overflow " + width + " " + name,
          );
          const report = await new AxeBuilder({ page })
            .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
            .analyze();
          check(
            report.violations.length === 0,
            JSON.stringify(
              report.violations.map((v) => ({
                id: v.id,
                nodes: v.nodes.map((n) => n.target),
              })),
            ),
          );
        }
      }
    }
    const out = process.env.MINIAPP_SCREENSHOT_DIR;
    if (out) {
      fs.mkdirSync(out, { recursive: true });
      await nav("Home").click();
      await page.setViewportSize({ width: 390, height: 844 });
      await page.screenshot({
        path: path.join(out, "home-mobile.png"),
        fullPage: true,
      });
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.screenshot({
        path: path.join(out, "home-desktop.png"),
        fullPage: true,
      });
    }
    admin = false;
    await page.reload();
    await nav("Settings").click();
    check(
      (await page.locator(".settings-group").count()) === 0,
      "non-admin management hidden",
    );
    failHistory = true;
    await nav("History").click();
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await page.getByRole("button", { name: "Try again" }).waitFor();
    check(
      await page.getByRole("button", { name: "Try again" }).isVisible(),
      "history error recoverable",
    );
    const preview = await browser.newPage();
    failHistory=false;live=true;await page.reload();await page.locator('md-linear-progress').waitFor();
    check(await page.locator('md-linear-progress').evaluate(el=>el.value===.42),'real Material progress value');
    await page.locator('#page-home .job-summary').click();
    await Promise.all([page.waitForResponse(r=>r.url().endsWith('/cancel')),page.getByRole('button',{name:'Cancel',exact:true}).click()]);
    check(posts.some(p=>p.path==='/api/jobs/live1/cancel'),'cancel uses scoped job API');
    await nav('History').click();await page.locator('#page-history .job-summary').click();uncertain=true;
    page.once('dialog',d=>d.dismiss());await page.getByRole('button',{name:'Retry',exact:true}).click();
    await page.locator('#page-history [role=alert]').waitFor();
    check(!posts.some(p=>p.body.confirm_duplicate_risk),'cancelled consent never retries');
    page.once('dialog',d=>d.accept());
    await Promise.all([page.waitForResponse(r=>r.request().method()==='POST'&&r.request().postDataJSON()?.confirm_duplicate_risk===true),page.getByRole('button',{name:'Retry',exact:true}).click()]);
    await nav('Home').click();
    const swipe=async(selector,dx,dy)=>page.locator(selector).evaluate((el,{dx,dy})=>{const start=new Touch({identifier:1,target:el,clientX:220,clientY:200});el.dispatchEvent(new TouchEvent('touchstart',{bubbles:true,touches:[start]}));const end=new Touch({identifier:1,target:el,clientX:220+dx,clientY:200+dy});el.dispatchEvent(new TouchEvent('touchend',{bubbles:true,changedTouches:[end]}));},{dx,dy});
    await swipe('#page-home .page-heading',-120,5);
    await page.waitForFunction(()=>document.querySelector('#page-history').hidden===false);check(await nav('History').getAttribute('aria-current')==='page','horizontal swipe navigates');
    await swipe('#page-history .page-heading',10,120);check(await nav('History').getAttribute('aria-current')==='page','vertical scroll does not navigate');
    await nav('Home').click();await swipe('#url',-120,0);check(await nav('Home').getAttribute('aria-current')==='page','editing field does not navigate');
    const production=fs.readFileSync(path.join(root,'static/material.js'),'utf8');
    check(!production.includes('local-demo-only')&&!production.includes('Невелика подорож до моря'),'demo code excluded from production');
    await preview.route("https://**/*", (r) => r.fulfill({ body: "" }));
    await preview.goto(pathToFileURL(path.join(root, "index.html")).href);
    await preview.waitForSelector("html[data-ready=true]");
    check(
      await preview.locator("#go").isDisabled(),
      "file preview never submits",
    );
    check(errors.length === 0, errors.join("\n"));
    await context.close();
    console.log(`${checks} redesign browser checks passed`);
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

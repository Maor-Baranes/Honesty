import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import http from "node:http";
import { chromium } from "playwright";

const html = await readFile(new URL("../Honesty.html", import.meta.url), "utf8");
const privacyHtml = await readFile(new URL("../privacy.html", import.meta.url), "utf8");
const termsHtml = await readFile(new URL("../terms.html", import.meta.url), "utf8");
const moderationHtml = await readFile(new URL("../moderation.html", import.meta.url), "utf8");
const deleteAccountHtml = await readFile(new URL("../delete-account.html", import.meta.url), "utf8");

function relativeLuminance(hex) {
  const values = hex.replace("#", "").match(/.{2}/g).map(value => parseInt(value, 16) / 255);
  const channels = values.map(value => value <= 0.04045
    ? value / 12.92
    : Math.pow((value + 0.055) / 1.055, 2.4));
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
}
function contrastRatio(first, second) {
  const a = relativeLuminance(first), b = relativeLuminance(second);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}
async function assertAccessiblePalette(page, label) {
  const palette = await page.evaluate(() => {
    const styles = getComputedStyle(document.documentElement);
    return {
      ink: styles.getPropertyValue("--ink").trim(),
      bg: styles.getPropertyValue("--bg").trim(),
      card: styles.getPropertyValue("--card").trim(),
      mute: styles.getPropertyValue("--mute").trim(),
      accent: styles.getPropertyValue("--ac").trim(),
      success: styles.getPropertyValue("--ok").trim(),
      fire: styles.getPropertyValue("--fire").match(/#[0-9a-f]{6}/gi) || []
    };
  });
  for (const [name, foreground, background] of [
    ["main text", palette.ink, palette.bg],
    ["secondary text", palette.mute, palette.card],
    ["accent text", palette.accent, palette.card],
    ["success text", palette.success, palette.card],
  ]) {
    assert.ok(contrastRatio(foreground, background) >= 4.5,
      label + " " + name + " contrast is below WCAG AA.");
  }
  assert.equal(palette.fire.length, 2, label + " primary button gradient is missing.");
  for (const stop of palette.fire) {
    assert.ok(contrastRatio("#ffffff", stop) >= 4.5,
      label + " primary button text contrast is below WCAG AA.");
  }
}
const server = http.createServer((request, response) => {
  const pathname = new URL(request.url, "http://localhost").pathname;
  const page = pathname === "/privacy.html" ? privacyHtml
    : pathname === "/terms.html" ? termsHtml
    : pathname === "/moderation.html" ? moderationHtml
    : pathname === "/delete-account.html" ? deleteAccountHtml
    : pathname === "/" || pathname === "/index.html" ? html : null;
  if (page) {
    response.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    response.end(page);
    return;
  }
  response.writeHead(404);
  response.end();
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));

let browser;
try {
  browser = await chromium.launch({ headless: true });
  const page = await browser.newPage();
  let forgotPayload;
  await page.route("**/api/auth/password/forgot", async (route) => {
    forgotPayload = route.request().postDataJSON();
    await new Promise((resolve) => setTimeout(resolve, 200));
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        message: "If an eligible account exists, a password-reset email will be sent shortly.",
      }),
    });
  });

  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.locator("#apiEmail").fill("browser-test@example.com");
  await page.locator("#apiPassword").fill("this-password-must-not-be-retained");
  const requestStarted = page.waitForRequest("**/api/auth/password/forgot");
  await page.getByRole("button", { name: "Forgot password?" }).click();
  await requestStarted;

  assert.equal(await page.locator("#apiPassword").inputValue(), "",
    "Forgot Password must clear the password immediately.");
  assert.deepEqual(forgotPayload, { email: "browser-test@example.com" });
  await page.getByRole("heading", { name: "Check your email" }).waitFor();
  assert.equal(await page.locator("#apiPassword").count(), 0,
    "The confirmation screen must not retain a password input.");
  assert.equal((await page.locator("#app").innerText()).includes("this-password-must-not-be-retained"), false,
    "The previous password must not appear in the rendered UI.");

  await page.getByRole("button", { name: "Back to login" }).click();
  await page.locator("#apiPassword").waitFor();
  assert.equal(await page.locator("#apiPassword").inputValue(), "",
    "Returning to login must not restore the previous password.");

  // Exercise the complete account-deletion journey against a mocked API.
  const deletionPage = await browser.newPage();
  let deletionPayload;
  let deletionCalls = 0;
  deletionPage.on("dialog", async (dialog) => {
    if (dialog.type() === "confirm") await dialog.accept();
    else if (dialog.type() === "prompt") await dialog.accept("correct-current-password");
    else await dialog.dismiss();
  });
  await deletionPage.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname.replace(/^\/api/, "");
    if (pathname === "/auth/login" && request.method() === "POST") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({access_token:"browser-test-token"})});
    } else if (pathname === "/me" && request.method() === "GET") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        user_id:42,email:"delete-browser-test@example.com",incoming_interests:0,interest_limit:5,
        profile:{id:42,name:"Browser Test",age:28,bio:"",city:"Be'er Sheva",country:"Israel",
          photo_urls:[],details:{sex:"f"},is_visible:true,preferences:{}}
      })});
    } else if (pathname === "/discover") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({profiles:[],balance:null})});
    } else if (pathname === "/matches") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({matches:[]})});
    } else if (pathname === "/likes/incoming") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({likes:[]})});
    } else if (pathname === "/blocks") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({blocked:[]})});
    } else if (pathname === "/matches/history") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({history:[]})});
    } else if (pathname === "/me" && request.method() === "DELETE") {
      deletionCalls++;
      deletionPayload = request.postDataJSON();
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({status:"deleted"})});
    } else {
      await route.fulfill({status:404,contentType:"application/json",body:JSON.stringify({error:"Unexpected test API request: "+request.method()+" "+pathname})});
    }
  });
  await deletionPage.goto(`http://127.0.0.1:${server.address().port}/`);
  assert.equal(await deletionPage.getByLabel("Email address").count(),1);
  assert.equal(await deletionPage.getByLabel("Password").count(),1);
  await deletionPage.locator("#apiEmail").fill("delete-browser-test@example.com");
  await deletionPage.locator("#apiPassword").fill("correct-current-password");
  await deletionPage.getByRole("button", {name:"Log in"}).click();
  await deletionPage.locator('[data-tab="me"]').click();
  await deletionPage.getByRole("button", {name:"Delete account"}).click();
  await deletionPage.getByRole("button", {name:"Log in"}).waitFor();
  assert.equal(deletionCalls, 1, "Account deletion must call the authenticated DELETE /me endpoint exactly once.");
  assert.deepEqual(deletionPayload, {password:"correct-current-password"});
  assert.equal(await deletionPage.evaluate(() => localStorage.getItem("honesty_api_token_v1")), null,
    "Successful account deletion must clear the saved authentication token.");
  assert.equal(await deletionPage.getByRole("button", {name:"Log in"}).count(), 1,
    "Successful account deletion must return the user to the welcome screen.");

  // A successful password change rotates the stored token while preserving
  // the current authenticated session.
  const passwordPage = await browser.newPage();
  let passwordChangePayload;
  let passwordChangeAuth;
  await passwordPage.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname.replace(/^\/api/, "");
    if (pathname === "/auth/login" && request.method() === "POST") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({access_token:"old-session-token"})});
    } else if (pathname === "/me" && request.method() === "GET") {
      passwordChangeAuth = request.headers()["authorization"];
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        user_id:43,email:"password-browser-test@example.com",incoming_interests:0,interest_limit:5,
        profile:{id:43,name:"Password Test",age:28,bio:"",city:"",country:"",
          photo_urls:[],details:{sex:"f"},is_visible:true,preferences:{}}
      })});
    } else if (pathname === "/discover") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({profiles:[],balance:null})});
    } else if (pathname === "/matches") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({matches:[]})});
    } else if (pathname === "/likes/incoming") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({likes:[]})});
    } else if (pathname === "/blocks") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({blocked:[]})});
    } else if (pathname === "/matches/history") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({history:[]})});
    } else if (pathname === "/me/password" && request.method() === "PUT") {
      passwordChangePayload = request.postDataJSON();
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        status:"password_changed",access_token:"rotated-session-token"
      })});
    } else {
      await route.fulfill({status:404,contentType:"application/json",body:JSON.stringify({error:"Unexpected test API request: "+request.method()+" "+pathname})});
    }
  });
  await passwordPage.goto(`http://127.0.0.1:${server.address().port}/`);
  await passwordPage.locator("#apiEmail").fill("password-browser-test@example.com");
  await passwordPage.locator("#apiPassword").fill("correct-current-password");
  await passwordPage.getByRole("button", {name:"Log in"}).click();
  await passwordPage.locator('[data-tab="me"]').click();
  assert.equal(await passwordPage.getByLabel("Current password").count(),1);
  assert.equal(await passwordPage.getByLabel("New password").count(),1);
  await passwordPage.locator("#currentPassword").fill("correct-current-password");
  await passwordPage.locator("#newPassword").fill("a-new-secure-password");
  const passwordRequest = passwordPage.waitForRequest(request =>
    request.url().includes("/api/me/password") && request.method() === "PUT"
  );
  await passwordPage.getByRole("button", {name:"Change password"}).click();
  await passwordRequest;
  await passwordPage.waitForFunction(() => localStorage.getItem("honesty_api_token_v1") === "rotated-session-token");
  assert.deepEqual(passwordChangePayload, {
    current_password:"correct-current-password",new_password:"a-new-secure-password"
  });
  assert.equal(passwordChangeAuth, "Bearer old-session-token");
  assert.equal(await passwordPage.locator("#currentPassword").inputValue(), "");
  assert.equal(await passwordPage.locator("#newPassword").inputValue(), "");

  // A temporary outage must preserve a valid saved session and offer retry.
  const offlinePage = await browser.newPage();
  await offlinePage.addInitScript(() => localStorage.setItem("honesty_api_token_v1","persisted-offline-token"));
  let offline = true;
  await offlinePage.route("**/api/**", async route => {
    if (offline) { await route.abort(); return; }
    const request = route.request();
    const pathname = new URL(request.url()).pathname.replace(/^\/api/, "");
    const payloads = {
      "/me": {user_id:77,email:"offline-test@example.com",incoming_interests:0,interest_limit:5,
        profile:{id:77,name:"Offline User",age:28,bio:"",city:"",country:"",photo_urls:[],details:{sex:"m"},is_visible:true,preferences:{}}},
      "/discover": {profiles:[],balance:null},
      "/matches": {matches:[]},
      "/likes/incoming": {likes:[]},
      "/blocks": {blocked:[]},
      "/matches/history": {history:[]}
    };
    if (request.method()==="GET" && payloads[pathname]) {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(payloads[pathname])});
    } else {
      await route.fulfill({status:404,contentType:"application/json",body:JSON.stringify({error:"Unexpected request"})});
    }
  });
  await offlinePage.goto(`http://127.0.0.1:${server.address().port}/`);
  await offlinePage.getByRole("button",{name:"Retry connection"}).waitFor();
  assert.equal(await offlinePage.evaluate(()=>localStorage.getItem("honesty_api_token_v1")),"persisted-offline-token",
    "A temporary network failure must not log the user out.");
  offline = false;
  await offlinePage.getByRole("button",{name:"Retry connection"}).click();
  await offlinePage.locator('[data-tab="find"]').waitFor();
  assert.equal(await offlinePage.evaluate(()=>localStorage.getItem("honesty_api_token_v1")),"persisted-offline-token",
    "A successful retry must restore the saved session.");
  await offlinePage.close();

  const expiredSessionPage = await browser.newPage();
  await expiredSessionPage.addInitScript(() => localStorage.setItem("honesty_api_token_v1","expired-session-token"));
  await expiredSessionPage.route("**/api/**", async route => {
    await route.fulfill({status:401,contentType:"application/json",body:JSON.stringify({error:"Unauthorized"})});
  });
  await expiredSessionPage.goto(`http://127.0.0.1:${server.address().port}/`);
  await expiredSessionPage.getByRole("button",{name:"Log in"}).waitFor();
  assert.equal(await expiredSessionPage.evaluate(()=>localStorage.getItem("honesty_api_token_v1")),null,
    "A rejected authentication token must be cleared rather than retried forever.");
  assert.equal(await expiredSessionPage.getByRole("button",{name:"Retry connection"}).count(),0);
  await expiredSessionPage.close();

  const welcomePage = await browser.newPage();
  await welcomePage.setViewportSize({width:360,height:800});
  await welcomePage.goto(`http://127.0.0.1:${server.address().port}/`);
  await assertAccessiblePalette(welcomePage, "welcome screen");
  assert.equal(await welcomePage.locator('footer.legal-links a[href="./privacy.html"]').count(),1);
  assert.equal(await welcomePage.locator('footer.legal-links a[href="./terms.html"]').count(),1);
  assert.equal(await welcomePage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth),false,
    "The welcome screen must not overflow horizontally on a 360px mobile viewport.");
  const focusTarget = welcomePage.getByRole("button", {name:"Log in"});
  await focusTarget.focus();
  const focusedControl = await focusTarget.evaluate(element => ({
    focused: element.matches(":focus"),
    style: getComputedStyle(element).outlineStyle,
    width: parseFloat(getComputedStyle(element).outlineWidth)
  }));
  assert.ok(focusedControl.focused, "The primary action must be keyboard-focusable.");
  assert.equal(focusedControl.style, "solid", "Focused controls must have a visible outline.");
  assert.ok(focusedControl.width >= 3, "Focus outline must be at least 3px.");
  await welcomePage.emulateMedia({ reducedMotion: "reduce" });
  const reducedMotionDuration = await welcomePage.evaluate(() =>
    parseFloat(getComputedStyle(document.querySelector("button")).transitionDuration)
  );
  assert.ok(reducedMotionDuration <= 0.00002,
    "Reduced-motion preference must suppress interface transitions.");
  await welcomePage.close();

  const privacyPage = await browser.newPage();
  await privacyPage.goto(`http://127.0.0.1:${server.address().port}/privacy.html`);
  await privacyPage.getByRole("heading", {name:"Privacy Policy"}).waitFor();
  assert.ok((await privacyPage.locator("body").innerText()).includes("profile photos"));
  await privacyPage.goto(`http://127.0.0.1:${server.address().port}/terms.html`);
  await privacyPage.getByRole("heading", {name:"Terms of Service"}).waitFor();
  assert.ok((await privacyPage.locator("body").innerText()).includes("at least 18"));
  await privacyPage.close();

  // Exercise the private moderation console with untrusted report text.
  const moderationPage = await browser.newPage();
  let reportReviewPayload;
  let verificationReviewPayload;
  let moderationTokenHeader;
  let reportReviewed = false;
  let verificationReviewed = false;
  await moderationPage.route("**/api/admin/**", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api/, "");
    moderationTokenHeader = request.headers()["x-admin-token"];
    if (path === "/admin/reports" && request.method() === "GET") {
      const reports = reportReviewed ? [] : [{
        id:1,reporter_id:2,reporter_name:"Reporter",reported_user_id:3,
        reported_name:"Target",match_id:77,reason:"Harassment",
        description:'<img src=x onerror="window.__xss=1">',
        created_at:"2026-12-18T12:00:00Z"
      }];
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({reports,has_more:false,next_cursor:null})});
    } else if (path === "/admin/verifications" && request.method() === "GET") {
      const requests = verificationReviewed ? [] : [{
        id:5,user_id:3,email:"member@example.com",profile_name:"Member",
        method:"Live Selfie Liveness Check",submitted_at:"2026-12-18T12:00:00Z"
      }];
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({requests,has_more:false,next_cursor:null})});
    } else if (path === "/admin/reports/1" && request.method() === "POST") {
      reportReviewPayload=request.postDataJSON();reportReviewed=true;
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({status:"reviewed"})});
    } else if (path === "/admin/verifications/5" && request.method() === "POST") {
      verificationReviewPayload=request.postDataJSON();verificationReviewed=true;
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({status:"approved"})});
    } else {
      await route.fulfill({status:404,contentType:"application/json",body:JSON.stringify({error:"Unexpected moderation request: "+request.method()+" "+path})});
    }
  });
  await moderationPage.goto(`http://127.0.0.1:${server.address().port}/moderation.html`);
  await moderationPage.locator("#adminToken").fill("moderation-test-secret");
  await moderationPage.getByRole("button",{name:"Connect"}).click();
  await moderationPage.getByRole("heading",{name:"Report #1 · Harassment"}).waitFor();
  await moderationPage.getByRole("heading",{name:"Verification #5"}).waitFor();
  assert.ok((await moderationPage.locator("#reportQueue").innerText()).includes('<img src=x onerror="window.__xss=1">'));
  assert.equal(await moderationPage.locator("#reportQueue img").count(),0,
    "Report descriptions must be rendered as text, not HTML.");
  assert.equal(await moderationPage.evaluate(() => window.__xss),undefined);
  await moderationPage.getByRole("button",{name:"Mark reviewed"}).click();
  await moderationPage.waitForFunction(() => document.querySelector("#reportQueue").innerText.includes("No open reports."));
  assert.deepEqual(reportReviewPayload,{status:"reviewed"});
  assert.equal(moderationTokenHeader,"moderation-test-secret");
  assert.equal(await moderationPage.getByRole("button",{name:"Approve"}).count(),0,
    "The moderation console must not approve identity without evidence collection.");
  await moderationPage.locator("#verification-note-5").fill("No evidence was submitted.");
  await moderationPage.getByRole("button",{name:"Reject request"}).click();
  await moderationPage.waitForFunction(() => document.querySelector("#verificationQueue").innerText.includes("No open verifications."));
  assert.deepEqual(verificationReviewPayload,{status:"rejected",note:"No evidence was submitted."});
  assert.equal(await moderationPage.evaluate(() => sessionStorage.getItem("honesty_admin_token_session")),"moderation-test-secret");
  await moderationPage.getByRole("button",{name:"Clear token"}).click();
  assert.equal(await moderationPage.evaluate(() => sessionStorage.getItem("honesty_admin_token_session")),null);
  await moderationPage.close();

  // The external account-deletion URL must work without an authenticated session.
  const deletionRequestPage = await browser.newPage();
  let deletionRequestPayload;
  await deletionRequestPage.route("**/api/auth/account-deletion/request", async route => {
    deletionRequestPayload=route.request().postDataJSON();
    await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
      message:"If an account with that email exists, a confirmation link will be sent shortly."
    })});
  });
  await deletionRequestPage.goto(`http://127.0.0.1:${server.address().port}/delete-account.html`);
  await deletionRequestPage.getByLabel("Account email address").fill("external-delete@example.com");
  await deletionRequestPage.getByRole("button",{name:"Send deletion link"}).click();
  await deletionRequestPage.getByText(/If an account with that email exists/).waitFor();
  assert.deepEqual(deletionRequestPayload,{email:"external-delete@example.com"});
  await deletionRequestPage.close();

  const deletionConfirmPage=await browser.newPage();
  let externalDeletionPayload;
  await deletionConfirmPage.route("**/api/auth/account-deletion/confirm",async route=>{
    externalDeletionPayload=route.request().postDataJSON();
    await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({status:"deleted"})});
  });
  await deletionConfirmPage.goto(`http://127.0.0.1:${server.address().port}/delete-account.html?token=single-use-delete-token`);
  await deletionConfirmPage.getByRole("button",{name:"Confirm permanent deletion"}).waitFor();
  assert.equal(new URL(deletionConfirmPage.url()).search,"",
    "The deletion token must be removed from the address bar after loading.");
  assert.equal(await deletionConfirmPage.evaluate(()=>localStorage.length+sessionStorage.length),0,
    "The deletion token must not be persisted in browser storage.");
  await deletionConfirmPage.getByRole("button",{name:"Confirm permanent deletion"}).click();
  await deletionConfirmPage.getByText(/account and associated personal data have been deleted/).waitFor();
  assert.deepEqual(externalDeletionPayload,{token:"single-use-delete-token"});
  await deletionConfirmPage.close();

  // Exercise the real-account chat UI's bounded history loading and incremental send flow.
  const chatPage = await browser.newPage();
  const messageReads = [];
  let messagePosts = 0;
  const profile = (id, name, sex) => ({
    id, name, age: id === 1 ? 28 : 29, bio: "", city: "", country: "",
    photo_urls: [], details: {sex}, is_visible: true, preferences: {}
  });
  const matchProfile = profile(2, "Chat Partner", "f");
  const currentProfile = profile(1, "Chat Browser", "m");
  const matchRecord = {
    id: 77, other: matchProfile,
    created_at: "2026-12-18T12:00:00Z",
    last_message_at: "2026-12-18T12:00:00Z",
    expires_at: "2026-12-20T12:00:00Z",
    ended: false
  };
  const makeMessages = (start, end) => Array.from({length:end-start+1}, (_,offset) => {
    const id = start + offset;
    return {
      id, sender_id: 2,
      body: id === 105 ? 'Message <img src=x onerror="window.__xss=1">' : `Message ${id}`,
      created_at: new Date(Date.UTC(2026,11,18,12,0,id)).toISOString()
    };
  });
  const latestMessages = makeMessages(106,205);
  const olderMessages = makeMessages(6,105);
  await chatPage.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname.replace(/^\/api/, "");
    if (pathname === "/auth/login" && request.method() === "POST") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({access_token:"chat-browser-token"})});
    } else if (pathname === "/me" && request.method() === "GET") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
        user_id:1,email:"chat-browser-test@example.com",incoming_interests:0,interest_limit:5,
        profile:currentProfile
      })});
    } else if (pathname === "/discover") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({profiles:[],balance:null})});
    } else if (pathname === "/matches" && request.method() === "GET") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({matches:[matchRecord]})});
    } else if (pathname === "/likes/incoming") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({likes:[]})});
    } else if (pathname === "/blocks") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({blocked:[]})});
    } else if (pathname === "/matches/history") {
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({history:[]})});
    } else if (pathname === "/matches/77/messages" && request.method() === "GET") {
      const before = url.searchParams.get("before_id");
      const after = url.searchParams.get("after_id");
      messageReads.push({before,after,limit:url.searchParams.get("limit")});
      if (before) {
        await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
          messages:olderMessages,has_more:false,oldest_message_id:6,newest_message_id:105
        })});
      } else if (after) {
        await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
          messages:[],has_more:false,oldest_message_id:null,newest_message_id:null
        })});
      } else {
        await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({
          messages:latestMessages,has_more:true,oldest_message_id:106,newest_message_id:205
        })});
      }
    } else if (pathname === "/matches/77/messages" && request.method() === "POST") {
      messagePosts++;
      await route.fulfill({status:201,contentType:"application/json",body:JSON.stringify({
        id:206,created_at:"2026-12-18T12:10:00Z"
      })});
    } else {
      await route.fulfill({status:404,contentType:"application/json",body:JSON.stringify({
        error:"Unexpected chat test API request: "+request.method()+" "+pathname
      })});
    }
  });
  await chatPage.goto(`http://127.0.0.1:${server.address().port}/`);
  await chatPage.locator("#apiEmail").fill("chat-browser-test@example.com");
  await chatPage.locator("#apiPassword").fill("correct-current-password");
  await chatPage.getByRole("button", {name:"Log in"}).click();
  await chatPage.locator('[data-tab="matches"]').click();
  await chatPage.locator('button[data-chat]').click();
  await chatPage.setViewportSize({width:360,height:800});
  assert.equal(await chatPage.evaluate(() => document.documentElement.scrollWidth > window.innerWidth),false,
    "The conversation screen must not overflow horizontally on a 360px mobile viewport.");
  await chatPage.locator("#log .msg").first().waitFor();
  assert.equal(await chatPage.locator("#log .msg").count(),100,
    "Opening a conversation should load only the latest 100 messages.");
  await chatPage.getByRole("button", {name:"Load older messages"}).click();
  await chatPage.waitForFunction(() => document.querySelectorAll("#log .msg").length === 200);
  assert.equal(await chatPage.locator("#log .msg").first().innerText(),"Message 6",
    "Older messages must be prepended in chronological order.");
  assert.equal(await chatPage.locator("#log .msg").last().innerText(),"Message 205",
    "The newest loaded message must remain at the end of the conversation.");
  assert.equal(await chatPage.locator("#log").getByText("Message 6",{exact:true}).count(),1);
  assert.equal(await chatPage.locator("#log").getByText("Message 205",{exact:true}).count(),1);
  const injectedText = 'Message <img src=x onerror="window.__xss=1">';
  assert.ok((await chatPage.locator("#log").innerText()).includes(injectedText),
    "Untrusted message markup must be displayed as text.");
  assert.equal(await chatPage.locator("#log img").count(),0,
    "Untrusted message markup must never create DOM elements.");
  assert.equal(await chatPage.evaluate(() => window.__xss), undefined,
    "Untrusted message markup must not execute.");
  await chatPage.locator("#chatInput").fill("Browser sent message");
  const sendResponse = chatPage.waitForResponse(response => {
    const request = response.request();
    return request.method() === "POST" && new URL(response.url()).pathname.endsWith("/matches/77/messages");
  });
  await chatPage.locator('[data-a="send_msg"]').click();
  assert.equal((await sendResponse).status(),201);
  await chatPage.locator("#log").getByText("Browser sent message",{exact:true}).waitFor();
  assert.equal(await chatPage.locator("#log .msg").count(),201,
    "Sending should append the returned message without reloading the full history.");
  assert.equal(messagePosts,1);
  assert.equal(messageReads.filter(item => !item.before && !item.after).length,1,
    "The UI should perform one initial bounded history read, not a full reload after sending.");
  assert.equal(messageReads.filter(item => item.before).length,1,
    "Older history should be fetched with a before_id cursor.");
  assert.equal(messageReads.filter(item => item.after).length,0,
    "No unnecessary polling request should be needed to display the sent message.");
  await assertAccessiblePalette(chatPage, "real-account chat");
  assert.equal(await chatPage.locator("#log").getAttribute("role"), "log");
  assert.equal(await chatPage.locator("#log").getAttribute("aria-live"), "polite");
  assert.equal(await chatPage.locator("#chatInput").getAttribute("aria-label"), "Message");
  assert.equal(await chatPage.locator('[data-a="send_msg"]').getAttribute("aria-label"), "Send message");

  console.log("Frontend auth, password rotation, account deletion, moderation, XSS safety, and chat pagination browser tests passed.");
} finally {
  if (browser) await browser.close();
  await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
}

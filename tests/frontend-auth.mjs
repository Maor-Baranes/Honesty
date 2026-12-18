import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import http from "node:http";
import { chromium } from "playwright";

const html = await readFile(new URL("../Honesty.html", import.meta.url), "utf8");
const server = http.createServer((request, response) => {
  if (request.url === "/" || request.url === "/index.html") {
    response.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    response.end(html);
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
  await page.getByRole("button", { name: /Use a real account/ }).click();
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
  await deletionPage.getByRole("button", {name:"Use a real account"}).click();
  await deletionPage.locator("#apiEmail").fill("delete-browser-test@example.com");
  await deletionPage.locator("#apiPassword").fill("correct-current-password");
  await deletionPage.getByRole("button", {name:"Log in"}).click();
  await deletionPage.locator('[data-tab="me"]').click();
  await deletionPage.getByRole("button", {name:"Delete account"}).click();
  await deletionPage.getByRole("button", {name:/Use a real account/}).waitFor();
  assert.equal(deletionCalls, 1, "Account deletion must call the authenticated DELETE /me endpoint exactly once.");
  assert.deepEqual(deletionPayload, {password:"correct-current-password"});
  assert.equal(await deletionPage.evaluate(() => localStorage.getItem("honesty_api_token_v1")), null,
    "Successful account deletion must clear the saved authentication token.");
  assert.equal(await deletionPage.getByRole("button", {name:/Use a real account/}).count(), 1,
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
  await passwordPage.getByRole("button", {name:"Use a real account"}).click();
  await passwordPage.locator("#apiEmail").fill("password-browser-test@example.com");
  await passwordPage.locator("#apiPassword").fill("correct-current-password");
  await passwordPage.getByRole("button", {name:"Log in"}).click();
  await passwordPage.locator('[data-tab="me"]').click();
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

  console.log("Frontend auth, password rotation, and account-deletion browser tests passed.");
} finally {
  if (browser) await browser.close();
  await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
}

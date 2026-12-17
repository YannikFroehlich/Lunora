import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

import { describe, expect, it } from "vitest";

// The worker is a Django template; only the URLs the page cache checks matter here.
const source = readFileSync(new URL("../app/templates/app/service-worker.js", import.meta.url), "utf8")
  .replace(/{% url '(\w+)' %}/g, "/$1/")
  .replace(/{%.*?%}/g, "");
const sandbox = { URL, self: { addEventListener() {} } };
runInNewContext(`${source}\nglobalThis.isCacheablePage = isCacheablePage;`, sandbox);

const cacheable = (path, options = {}) => {
  const url = `https://lunora.test${path}`;
  const response = { ok: true, redirected: false, url, headers: new Headers(options.headers), ...options.response };
  return sandbox.isCacheablePage({ url }, response);
};

describe("isCacheablePage", () => {
  it("keeps normal pages", () => {
    expect(cacheable("/home/")).toBe(true);
  });

  it("skips redirected, failed, login, logout and no-store pages", () => {
    expect(cacheable("/home/", { response: { redirected: true, url: "https://lunora.test/login/" } })).toBe(false);
    expect(cacheable("/home/", { response: { ok: false } })).toBe(false);
    expect(cacheable("/login/")).toBe(false);
    expect(cacheable("/login/zwei-faktor/")).toBe(false);
    expect(cacheable("/logout/")).toBe(false);
    expect(cacheable("/x/", { headers: { "Cache-Control": "private, no-store" } })).toBe(false);
  });
});

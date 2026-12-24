import { describe, expect, it } from "vitest";
import { storeLabel } from "./store-label";

describe("storeLabel", () => {
  it("drops the folders all stores share", () => {
    const roots = ["/srv/a/magento", "/srv/b/magento"];
    expect(roots.map((r) => storeLabel(r, roots))).toEqual(["a/magento", "b/magento"]);
  });

  it("keeps the whole path of the only store", () => {
    expect(storeLabel("/srv/a", ["/srv/a", "/srv/a"])).toBe("/srv/a");
  });

  it("is never empty, also for a store inside another one", () => {
    const roots = ["/srv", "/srv/a"];
    expect(roots.map((r) => storeLabel(r, roots))).toEqual(["srv", "a"]);
  });
});

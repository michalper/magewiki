import { describe, expect, it } from "vitest";
import ChatLayout, { metadata as chat } from "./chat/layout";
import ModulesLayout, { metadata as modules } from "./modules/layout";
import ReposLayout, { metadata as repos } from "./repos/layout";
import SettingsLayout, { metadata as settings } from "./settings/layout";
import StatsLayout, { metadata as stats } from "./stats/layout";

describe("tab titles", () => {
  it.each([
    ["Chat", chat, ChatLayout],
    ["Modules", modules, ModulesLayout],
    ["Repos", repos, ReposLayout],
    ["Settings", settings, SettingsLayout],
    ["Stats", stats, StatsLayout],
  ])("%s has its own title and only passes its page on", (title, metadata, Layout) => {
    expect(metadata.title).toEqual({ default: title, template: "%s · MageWiki-AI" });
    expect(Layout({ children: title })).toBe(title);
  });
});

import { View, div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input } from "gpui-base";
import { closeOverlay, focused, props, spaces, theme } from "herdr";
import { keyFromBranch, normalizeKey } from "./jira-key.js";
import { openIssue, readSettings } from "./link.js";

export default class OpenJiraIssue extends View {
  init(_props, cx) {
    const now = focused();
    // The pane to split. Read it before the dialog takes the keyboard.
    this.pane = now?.pane ?? null;
    const branch = spaces().find((s) => s.id === now?.space)?.branch;
    const guess = keyFromBranch(branch) ?? "";
    this.text = guess;
    this.error = "";
    this.input = InputState.new({ value: guess, placeholder: "ACME-483" });
    if (guess) this.input.set_selected_range({ start: 0, end: guess.length });
    this.input.on("change", (_e, cx) => { this.text = this.input.value(); this.error = ""; cx.notify(); });
    this.input.on("submit", (_e, cx) => this.submit(cx));
    this.input.focus();
    cx.timer.after(600, () => this.input.focus());
    this.handle = cx.focus_handle();
    this.settingsMissing = false;
    cx.spawn(async (cx) => {
      this.settingsMissing = !(await readSettings());
      cx.notify();
    });
  }

  close() {
    const overlay = props()?.overlay;
    if (overlay) closeOverlay(overlay);
  }

  submit(cx) {
    const key = normalizeKey(this.text);
    if (!key) {
      this.error = "A Jira key looks like ACME-483.";
      cx.notify();
      return;
    }
    this.close();
    openIssue(key, this.pane);
  }

  render() {
    const t = theme();
    const button = (id, text, primary, action) => h_flex().id(id).h(32).px(14).items_center().rounded(8)
      .border_1().border_color(primary ? t.solid : t.input).bg(primary ? t.solid : t.raised)
      .text_color(primary ? t.solid_foreground : t.foreground).text_size(12.5).font_medium().cursor_pointer()
      .hover((s) => s.opacity(0.88)).on_click(action).child(text);
    const note = (text, color) => div().pt(6).text_size(11.5).text_color(color).child(text);
    return v_flex().id("jira-issue").track_focus(this.handle)
      .on_key_down((e, cx) => { if (e.key === "escape") { this.close(); cx.stop_propagation(); } })
      .w_full().min_h(0).p(18).bg(t.popover).text_color(t.foreground)
      .child(h_flex().items_center()
        .child(div().flex_1().text_size(15).font_semibold().child("Open Jira issue"))
        .child(div().text_size(11).text_color(t.dim).child("Esc")))
      .child(div().pt(16).pb(7).text_size(11.5).text_color(t.dim).child("Issue key"))
      .child(Input.new(this.input).h(36).px(10).rounded(9).border_1().border_color(t.accent).bg(t.background)
        .text_size(12.8).text_color(t.foreground))
      .when(Boolean(this.error), (el) => el.child(note(this.error, t.blocked)))
      .when(this.settingsMissing, (el) => el.child(note(
        "No settings.json in mods/jira-issue. Copy settings.example.json and set your site and email.", t.blocked)))
      .child(note("The issue opens in a pane at the right.", t.dim))
      .child(h_flex().pt(20).gap(8).justify_end()
        .child(button("ji-cancel", "Cancel", false, () => this.close()))
        .child(button("ji-open", "Open", true, (_e, cx) => this.submit(cx))));
  }
}

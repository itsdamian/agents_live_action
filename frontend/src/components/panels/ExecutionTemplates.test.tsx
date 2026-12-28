// The template menu lists what the server offers, with a readable name per language.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import type { ExecutionTemplate } from "../../types/api";
import { ready } from "../../test/factories";
import { executionOverview, renderWith, stubApi } from "../../test/render";
import { ExecutionPanel } from "./ExecutionPanel";

const template = (name: string, image: string): ExecutionTemplate => ({
  name, enabled: false, template: name, image, env: { HOME: "/tmp" },
  commands: [{ argv: [name, "test"], required: true, timeout_s: 120, fail_on_output: false }],
  total_timeout_s: 300, exclude: [], suggest_allow: [], max_suggested: 3,
});

async function mount(templates: ExecutionTemplate[] | Error) {
  const api = stubApi({
    execution: vi.fn().mockResolvedValue(executionOverview({ enabled: false, mode: "fake" })),
    executionTemplates: templates instanceof Error ? vi.fn().mockRejectedValue(templates) : vi.fn().mockResolvedValue({ templates }),
  });
  renderWith(<ExecutionPanel />, ready(), { api, projectId: "demo" });
  await screen.findByTestId("runner-status");
  return within(screen.getByLabelText("範本")).getAllByRole("option").map((o) => o.textContent);
}

it("names every language, and a template this page does not know by its key", async () => {
  const names = ["go", "java", "python", "typescript", "node", "rust", "cpp", "php", "csharp", "ruby", "zig"];
  expect(await mount(names.map((n) => template(n, `img-${n}`)))).toEqual([
    "自訂", "Go", "Java（Maven）", "Python", "TypeScript（Node）", "JavaScript（Node）", "Rust", "C++（CMake）", "PHP", "C#（.NET）", "Ruby", "zig",
  ]);
  await userEvent.selectOptions(screen.getByLabelText("範本"), "python");
  expect(screen.getByLabelText("第 1 個指令")).toHaveValue("python test");
});

it("keeps showing the template in use when the list cannot be read", async () => {
  expect(await mount(new Error("offline"))).toEqual(["自訂", "Go"]);
});

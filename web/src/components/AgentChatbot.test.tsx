import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AgentChatbot from "./AgentChatbot";

const mockUseApi = vi.fn();

vi.mock("../api/hooks", () => ({
  useApi: (...args: unknown[]) => mockUseApi(...args),
}));

vi.mock("../features/assistant/useRunStream", () => ({
  useRunStream: () => ({ label: "", done: null, error: "" }),
}));

describe("AgentChatbot", () => {
  beforeEach(() => {
    mockUseApi.mockReset();
  });

  it("renders floating trigger button in initial closed state", () => {
    mockUseApi.mockReturnValue({
      data: { user: { display_name: "Alice", role: "viewer" } },
      loading: false,
      error: null,
    });

    const html = renderToStaticMarkup(<AgentChatbot />);
    expect(html).toContain("chatbot-trigger");
    expect(html).toContain('aria-expanded="false"');
    expect(html).not.toContain('id="chatbot-popover"');
  });

  it("requests /api/v1/account without auto-polling", () => {
    mockUseApi.mockReturnValue({
      data: { user: { display_name: "Admin", role: "operator" } },
      loading: false,
      error: null,
    });

    renderToStaticMarkup(<AgentChatbot />);
    expect(mockUseApi).toHaveBeenCalledWith("/api/v1/account", false);
  });
});

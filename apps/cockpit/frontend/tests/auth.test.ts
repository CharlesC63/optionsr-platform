import { describe, it, expect, beforeEach } from "vitest";
import {
  clearTokens,
  getAccessToken,
  hostedUiUrl,
  parseHashTokens,
  setTokens,
} from "../src/lib/auth";

describe("auth helpers", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("stores and retrieves tokens", () => {
    setTokens("a", "b");
    expect(getAccessToken()).toBe("a");
    clearTokens();
    expect(getAccessToken()).toBeNull();
  });

  it("parses hash tokens", () => {
    const out = parseHashTokens("#access_token=AAA&id_token=BBB&token_type=Bearer");
    expect(out.access).toBe("AAA");
    expect(out.id).toBe("BBB");
  });

  it("builds the hosted-ui URL", () => {
    const url = hostedUiUrl({
      version: "x",
      feature_flag_writes: false,
      cognito_user_pool_id: "us-east-1_AbCdEf",
      cognito_app_client_id: "client123",
      cognito_region: "us-east-1",
    });
    expect(url).toContain("AbCdEf.auth.us-east-1.amazoncognito.com");
    expect(url).toContain("client_id=client123");
    expect(url).toContain("response_type=token");
  });
});

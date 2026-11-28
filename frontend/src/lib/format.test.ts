import { describe, expect, it } from "vitest";
import { DASH, cents, compact, countdown, direction, freshness, nyDateTime, nyTime, num, pct, sci, signedCents, signedUsd, timeAgo, usd } from "./format";

describe("money", () => {
  it("formats dollars", () => {
    expect(usd(1234.5)).toBe("$1,234.50");
    expect(usd(-41)).toBe("-$41.00");
    expect(usd(59165.04, 0)).toBe("$59,165");
    expect(usd(null)).toBe(DASH);
    expect(usd(Number.NaN)).toBe(DASH);
  });

  it("marks direction with a glyph, not only colour", () => {
    expect(signedUsd(12.345)).toBe("▲ $12.35");
    expect(signedUsd(-5)).toBe("▼ $5.00");
    expect(signedUsd(0.001)).toBe("$0.00");
    expect(direction(3)).toBe("up");
    expect(direction(-3)).toBe("down");
    expect(direction(0)).toBe("flat");
    expect(direction(undefined)).toBe("flat");
  });

  it("formats contract prices in cents, including sub-cent ticks", () => {
    expect(cents(0.41)).toBe("41¢");
    expect(cents(0.021)).toBe("2.1¢");
    expect(cents(1)).toBe("100¢");
    expect(signedCents(0.043)).toBe("▲ 4.3¢");
    expect(signedCents(-0.0175)).toBe("▼ 1.8¢");
    expect(signedCents(0)).toBe("0.0¢");
  });
});

describe("numbers", () => {
  it("formats percentages, plain and compact numbers", () => {
    expect(pct(0.5321)).toBe("53.2%");
    expect(num(1234.567, 1)).toBe("1,234.6");
    expect(compact(1234)).toBe("1.2k");
    expect(compact(2_500_000)).toBe("2.5M");
    expect(compact(42)).toBe("42");
    expect(compact(12.34)).toBe("12.3");
  });

  it("keeps small Greeks readable", () => {
    expect(sci(0.00127)).toBe("1.27e-3");
    expect(sci(0.6368)).toBe("0.637");
    expect(sci(37.524)).toBe("37.5");
    expect(sci(0)).toBe("0");
    expect(sci(null)).toBe(DASH);
  });
});

describe("time", () => {
  it("counts down", () => {
    expect(countdown(3725)).toBe("1:02:05");
    expect(countdown(65)).toBe("1:05");
    expect(countdown(-4)).toBe("0:00");
  });

  it("says how long ago", () => {
    expect(timeAgo(995, 1000)).toBe("5s ago");
    expect(timeAgo(1000 - 12 * 60, 1000)).toBe("12m ago");
    expect(timeAgo(1000 - 3 * 3600, 1000)).toBe("3h ago");
    expect(timeAgo(1000 - 2 * 86400, 1000)).toBe("2d ago");
  });

  it("displays New York time", () => {
    const ts = Date.UTC(2026, 10, 28, 13, 0, 5) / 1000; // 13:00:05 UTC = 8:00:05 AM EST
    expect(nyTime(ts)).toBe("8:00:05 AM");
    expect(nyDateTime(ts)).toBe("Nov 28, 8:00 AM ET");
  });

  it("maps data age to health", () => {
    expect(freshness(2)).toBe("ok");
    expect(freshness(15)).toBe("warn");
    expect(freshness(90)).toBe("bad");
    expect(freshness(null)).toBe("bad");
  });
});

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import ShipmentsPage from "./ShipmentsPage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("filters the loaded list by customer and status without another request", async () => {
  const summary = {
    document_count: 0, extracted_count: 0, failed_count: 0, critical_unreviewed: 0,
    created_at: "2026-01-01T00:00:00Z",
  };
  const list = vi.spyOn(api, "listShipments").mockResolvedValue([
    { ...summary, id: 1, code: "A01", customer_name: "Công ty Mẫu", status: "EXPORTED" },
    { ...summary, id: 2, code: "B02", customer_name: null, status: "DRAFT" },
  ]);
  const cache = new QueryClient();
  render(<QueryClientProvider client={cache}><MemoryRouter><ShipmentsPage /></MemoryRouter></QueryClientProvider>);
  await screen.findByRole("link", { name: "B02" });
  const search = screen.getByRole("searchbox");
  fireEvent.change(search, { target: { value: "  MẪU  " } });
  expect(screen.getByRole("link", { name: "A01" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "B02" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Bản nháp" }));
  expect(screen.queryByRole("link", { name: "A01" })).toBeNull();
  fireEvent.change(search, { target: { value: "" } });
  expect(screen.getByRole("link", { name: "B02" })).toBeTruthy();
  expect(list).toHaveBeenCalledTimes(1);
});

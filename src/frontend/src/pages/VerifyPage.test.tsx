import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { VerifyPreviewResponse } from "../api/types";
import VerifyPage from "./VerifyPage";
import { api } from "../api/client";

vi.mock("../api/client", () => ({
  api: {
    verifyPreview: vi.fn(),
    createExport: vi.fn(),
    getDeclarationComparison: vi.fn(),
    saveDeclarationComparison: vi.fn(),
    compareDeclaration: vi.fn(),
    deleteDeclarationComparison: vi.fn(),
    exportDownloadUrl: vi.fn((id: number) => `/api/v1/exports/${id}/download`),
    exportReportUrl: vi.fn((id: number) => `/api/v1/exports/${id}/report`),
    documentFileUrl: vi.fn((id: number) => `/api/v1/documents/${id}/file`),
    listExports: vi.fn(),
  },
}));

vi.mock("../components/DocumentViewer", () => ({
  DocumentSource: ({ doc }: { doc: { filename: string } }) => <div>preview:{doc.filename}</div>,
}));

const verifyPreview = vi.mocked(api.verifyPreview);
const createExport = vi.mocked(api.createExport);
const savedFile = { upload_id: "test-upload", filename: "declaration.PDF", result: null };

function preview(overrides: Partial<VerifyPreviewResponse> = {}): VerifyPreviewResponse {
  const fields = [
    {
      field_key: "transport.gross_weight_kg",
      label_vi: "Trọng lượng cả bì (kg)",
      value: "26400",
      unit: "kg",
      page: 1,
      cell_ref: null,
      bbox: [0.1, 0.2, 0.3, 0.25],
      provenance_type: "TEXT_LAYER",
      review_status: "CONFIRMED",
      critical: true,
    },
    {
      field_key: "transport.waybill_no",
      label_vi: "Số vận đơn",
      value: "YMJAI245332642",
      unit: null,
      page: 1,
      cell_ref: null,
      bbox: null,
      provenance_type: "TEXT_LAYER",
      review_status: "UNREVIEWED",
      critical: true,
    },
  ];
  return {
    shipment: { id: 1, code: "LS2628", status: "NEEDS_REVIEW" },
    documents: [
      {
        id: 10,
        filename: "bill.pdf",
        doc_type: "TRANSPORT_DOCUMENT",
        status: "EXTRACTED",
        error: null,
        page_count: 1,
        has_text_layer: true,
        fields,
      },
    ],
    field_count: fields.length,
    critical_open: 1,
    rows: fields.map((field) => ({ ...field, filename: "bill.pdf", doc_type: "TRANSPORT_DOCUMENT", provenance: "Text Layer" })),
    ...overrides,
  };
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/shipments/1/verify"]}>
        <Routes>
          <Route path="/shipments/:id/verify" element={<VerifyPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("VerifyPage", () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
    verifyPreview.mockResolvedValue(preview());
    vi.mocked(api.getDeclarationComparison).mockResolvedValue(null);
    vi.mocked(api.saveDeclarationComparison).mockResolvedValue(savedFile);
    vi.mocked(api.deleteDeclarationComparison).mockResolvedValue(undefined);
    createExport.mockResolvedValue({
      id: 7,
      mode: "FINAL",
      filled: 2,
      missing: [],
      warnings: [],
      filename: "LS2628_tokhai_import_v1_FINAL_20260101_120000.xlsx",
    });
  });

  it("builds the final xlsx as soon as the page opens", async () => {
    renderPage();

    await screen.findByRole("link", { name: "Tải file Excel" });
    expect(createExport).toHaveBeenCalledWith(1, "tokhai_import_v1");
    expect(screen.getByRole("link", { name: "Tải file Excel" }).getAttribute("href")).toBe(
      "/api/v1/exports/7/download",
    );
  });

  it("lists extracted values beside the source document and highlights on click", async () => {
    renderPage();

    await screen.findByText("Trọng lượng cả bì (kg)");
    expect(screen.getByText("26400")).not.toBeNull();
    expect(screen.getByText("preview:bill.pdf")).not.toBeNull();
    expect(screen.getByText("1 trường cần xem lại")).not.toBeNull();

    fireEvent.click(screen.getByText("Trọng lượng cả bì (kg)"));
    await screen.findByText(/Đang đánh dấu: Trọng lượng cả bì/);
  });

  it("switches the source panel when another document is picked", async () => {
    const base = preview();
    verifyPreview.mockResolvedValue({
      ...base,
      documents: [
        base.documents[0],
        { ...base.documents[0], id: 11, filename: "invoice.pdf", fields: [] },
      ],
    });
    renderPage();

    await screen.findByText("preview:bill.pdf");
    fireEvent.click(screen.getByTitle("invoice.pdf"));
    await screen.findByText("preview:invoice.pdf");
    await screen.findByText("Chưa có dữ liệu trích xuất");
  });

  it("shows the export error with a retry when generation fails", async () => {
    createExport.mockRejectedValueOnce(new Error("Lô hàng chưa có dữ liệu trích xuất"));
    renderPage();

    await screen.findByText("Không tạo được file Excel");
    expect(screen.getByText("Lô hàng chưa có dữ liệu trích xuất")).not.toBeNull();

    createExport.mockResolvedValueOnce({
      id: 8,
      mode: "FINAL",
      filled: 1,
      missing: [],
      warnings: [],
      filename: "retry.xlsx",
    });
    fireEvent.click(screen.getByRole("button", { name: "Thử lại" }));
    await screen.findByRole("link", { name: "Tải file Excel" });
  });

  it("renders the declaration control while the document preview is still pending", () => {
    verifyPreview.mockImplementationOnce(() => new Promise(() => {}));
    renderPage();

    const summary = screen.getByText("Đối chiếu với tờ khai");
    expect(summary.tagName).toBe("SUMMARY");
    expect(summary.closest("details")).not.toBeNull();
    const input = screen.getByLabelText("Chọn tờ khai PDF hoặc Excel");
    expect(input.getAttribute("accept")).toContain(".pdf");
    expect(createExport).not.toHaveBeenCalled();
  });

  it("puts the seller name before the seller address and finds both without accents", async () => {
    const base = preview();
    const example = base.documents[0].fields[0];
    base.documents[0].fields = [
      { ...example, field_key: "party.seller.address", label_vi: "Địa chỉ", value: "80 Export Road" },
      { ...example, field_key: "party.buyer", label_vi: "Bên mua", value: "Local Buyer" },
      { ...example, field_key: "party.seller", label_vi: "Bên bán", value: "Acme Exports" },
    ];
    verifyPreview.mockResolvedValueOnce(base);
    renderPage();
    await screen.findByText("Acme Exports");
    const input = screen.getByRole("searchbox", { name: "Tìm trong giá trị trích xuất" });
    fireEvent.change(input, { target: { value: "nguoi ban" } });
    const rows = screen.getAllByRole("row");
    expect(rows[1].textContent).toContain("Acme Exports");
    expect(rows[2].textContent).toContain("80 Export Road");
    expect(screen.queryByText("Local Buyer")).toBeNull();
  });

  it("filters declaration comparison by a source value or a status", async () => {
    const entry = { label: "Tên người nhập khẩu", shipment_value: "Demo Import Co.",
      declaration_value: "Demo Import Co.", page: 1, cell_ref: null };
    vi.mocked(api.compareDeclaration).mockResolvedValueOnce({
      ...savedFile,
      result: {
        filename: savedFile.filename, compared: 2, matched: 1, mismatched: 1, skipped: 0,
        matches: [entry],
        differences: [{ ...entry, label: "Đơn vị đóng gói", shipment_value: "PALLETS",
          declaration_value: "PP", reason: "Đơn vị khác nhau" }],
      },
    });
    renderPage();
    const summary = screen.getByText("Đối chiếu với tờ khai");
    summary.closest("details")?.setAttribute("open", "");
    const input = screen.getByLabelText<HTMLInputElement>("Chọn tờ khai PDF hoặc Excel");
    await waitFor(() => expect(input.disabled).toBe(false));
    fireEvent.change(input, {
      target: { files: [new File(["file"], "declaration.pdf")] },
    });
    await screen.findByText(savedFile.filename);
    fireEvent.click(screen.getByRole("button", { name: "Bắt đầu đối chiếu" }));
    const search = await screen.findByRole("searchbox", { name: "Tìm trong kết quả đối chiếu tờ khai" });
    fireEvent.change(search, { target: { value: "glory" } });
    expect(screen.getByText("Tên người nhập khẩu")).not.toBeNull();
    expect(screen.queryByText("PALLETS")).toBeNull();
    fireEvent.change(search, { target: { value: "sai lech" } });
    expect(screen.getByText("PALLETS")).not.toBeNull();
    expect(screen.queryByText("Tên người nhập khẩu")).toBeNull();
    expect(api.compareDeclaration).toHaveBeenCalledWith(1, savedFile.upload_id);
  });

  it("accepts one dropped declaration and lets the user replace it", async () => {
    renderPage();
    screen.getByText("Đối chiếu với tờ khai").closest("details")?.setAttribute("open", "");
    const dropzone = screen.getByRole<HTMLButtonElement>("button", { name: "Kéo thả hoặc chọn tệp tờ khai" });
    await waitFor(() => expect(dropzone.disabled).toBe(false));
    fireEvent.drop(dropzone, { dataTransfer: { files: [new File([], "invoice.jpg")] } });
    expect(screen.getByText("Hãy chọn tờ khai PDF hoặc Excel.")).not.toBeNull();

    fireEvent.drop(dropzone, { dataTransfer: { files: [new File(["pdf"], "declaration.PDF")] } });
    await screen.findByText("declaration.PDF");
    expect((screen.getByRole("button", { name: "Bắt đầu đối chiếu" }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Xóa tệp" }));
    await screen.findByText("Kéo thả tờ khai vào đây");
    await waitFor(() => expect(document.activeElement).toBe(dropzone));
    expect(api.deleteDeclarationComparison).toHaveBeenCalledWith(1, savedFile.upload_id);
    expect(api.compareDeclaration).not.toHaveBeenCalled();
  });

  it("restores the result after reopening and clears it when the saved upload is removed", async () => {
    const result = {
      filename: savedFile.filename, compared: 1, matched: 1, mismatched: 0, skipped: 0,
      matches: [{ label: "Số hóa đơn", shipment_value: "00111", declaration_value: "00111", page: 1, cell_ref: null }],
      differences: [],
    };
    vi.mocked(api.getDeclarationComparison)
      .mockResolvedValueOnce({ ...savedFile, result })
      .mockResolvedValueOnce({ ...savedFile, result })
      .mockResolvedValue(null);
    const first = renderPage();
    await screen.findByText("Trùng khớp 1");
    first.unmount();
    renderPage();
    await screen.findByText("Trùng khớp 1");
    expect(screen.getByText("Đối chiếu với tờ khai").closest("details")?.open).toBe(true);
    expect(api.compareDeclaration).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Xóa tệp" }));
    await waitFor(() => expect(screen.queryByText("Trùng khớp 1")).toBeNull());
  });
});

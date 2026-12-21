import { useEffect, useId, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { formatApiTimestamp } from "../api/timestamps";
import type { ShipmentStatus, ShipmentSummary } from "../api/types";
import ShipmentHero from "../components/ShipmentHero";
import {
  Button,
  Callout,
  Chip,
  Container,
  EmptyState,
  LocalizedStatus,
  PageHeader,
  Section,
  Spinner,
  StatusBadge,
  Table,
  TableHeadCell,
} from "../components/ui";

const STATUS_OPTIONS: { value: "" | ShipmentStatus; label: string }[] = [
  { value: "", label: "Tất cả" },
  { value: "DRAFT", label: "Bản nháp" },
  { value: "PROCESSING", label: "Đang xử lý" },
  { value: "NEEDS_REVIEW", label: "Cần xem lại" },
  { value: "READY_TO_EXPORT", label: "Sẵn sàng xuất" },
  { value: "EXPORTED", label: "Đã xuất" },
];

const CARD = "rounded-lg border border-hairline bg-canvas";
const CELL = "py-4 pr-3 align-top";

function ShipmentRow({ shipment }: { shipment: ShipmentSummary }) {
  const cache = useQueryClient();
  const removal = useMutation({
    mutationFn: () => api.deleteShipment(shipment.id),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["shipments"] }),
  });
  const critical = shipment.critical_unreviewed > 0;

  return (
    <tr className="border-t border-divider transition-colors duration-150 hover:bg-parchment">
      <td className={`${CELL} pl-6`}>
        <Link
                to={`/shipments/${shipment.id}/${
                  shipment.status === "PROCESSING" ? "processing" : shipment.document_count === 0 ? "upload" : "review"
                }`}
          className="type-body-strong text-action active:opacity-70"
        >
          {shipment.code}
        </Link>
      </td>
      <td className={`${CELL} type-body text-ink-80`}>
        {shipment.customer_name || <span className="text-ink-48">—</span>}
      </td>
      <td className={CELL}>
        <StatusBadge status={shipment.status} />
      </td>
      <td className={`${CELL} type-body text-right tabular-nums text-ink-80`}>{shipment.document_count}</td>
      <td className={`${CELL} type-body text-right tabular-nums text-ink-80`}>{shipment.extracted_count}</td>
      <td className={`${CELL} type-caption whitespace-nowrap tabular-nums text-ink-48`}>
        {formatApiTimestamp(shipment.created_at)}
      </td>
      <td className={`${CELL} pr-6 text-right`}>
        {critical ? (
          <LocalizedStatus tone="red">{shipment.critical_unreviewed} cần xem lại</LocalizedStatus>
        ) : (
          <span className="type-caption text-ink-48">—</span>
        )}
      </td>
      <td className={CELL}>
        <div className="flex items-center gap-4 whitespace-nowrap">
          <Link to={`/shipments/${shipment.id}/upload?mode=append`} aria-label={`Bổ sung tệp cho lô ${shipment.code}`}
            className="type-caption text-action hover:underline active:opacity-70">
            Bổ sung tệp
          </Link>
          <button type="button" aria-label={`Xóa lô ${shipment.code}`}
            className="type-caption text-red-700 disabled:opacity-40"
            disabled={shipment.status === "PROCESSING" || removal.isPending}
            title={shipment.status === "PROCESSING" ? "Chờ xử lý xong để xóa" : undefined}
            onClick={() => {
              if (window.confirm(`Xóa lô ${shipment.code} khỏi danh sách? Chứng từ vẫn được lưu trong hệ thống.`)) removal.mutate();
            }}>{removal.isPending ? "Đang xóa…" : "Xóa"}</button>
        </div>
        {removal.isError && <p role="alert">{removal.error.message}</p>}
      </td>
    </tr>
  );
}

function FormField({ label, htmlFor, children }: { label: string; htmlFor: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={htmlFor} className="type-caption-strong text-ink">
        {label}
      </label>
      {children}
    </div>
  );
}

const INPUT_CLASS =
  "h-11 w-full rounded-md border border-hairline bg-canvas px-3 type-body text-ink placeholder:text-ink-48 " +
  "transition-colors duration-150 focus:border-action focus:outline-none";

function CreateShipmentForm({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const codeId = useId();
  const customerId = useId();
  const [code, setCode] = useState("");
  const [customerName, setCustomerName] = useState("");

  const mutation = useMutation({
    mutationFn: () =>
      api.createShipment({
        code: code.trim(),
        customer_name: customerName.trim() || undefined,
      }),
    onSuccess: async (created) => {
      await queryClient.invalidateQueries({ queryKey: ["shipments"] });
      navigate(`/shipments/${created.id}/upload`);
    },
  });

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!code.trim() || mutation.isPending) return;
    mutation.mutate();
  }

  return (
    <form id="tao-lo-hang" onSubmit={handleSubmit} className={`${CARD} mb-6 p-6`} aria-label="Tạo lô hàng mới">
      <div className="grid gap-5 sm:grid-cols-2">
        <FormField label="Mã lô hàng" htmlFor={codeId}>
          <input
            id={codeId}
            value={code}
            onChange={(e) => setCode(e.target.value)}
            placeholder="VD: IMP-2026-001"
            autoFocus
            className={INPUT_CLASS}
          />
        </FormField>
        <FormField label="Khách hàng" htmlFor={customerId}>
          <input
            id={customerId}
            value={customerName}
            onChange={(e) => setCustomerName(e.target.value)}
            placeholder="Tên khách hàng (không bắt buộc)"
            className={INPUT_CLASS}
          />
        </FormField>
      </div>

      {mutation.isError && (
        <div className="mt-5">
          <Callout tone="critical" title="Không tạo được lô hàng">
            {mutation.error.message}
          </Callout>
        </div>
      )}

      <div className="mt-6 flex items-center justify-end gap-3">
        <Button variant="ghost" type="button" onClick={onDone} disabled={mutation.isPending}>
          Hủy
        </Button>
        <Button variant="primary" type="submit" disabled={!code.trim() || mutation.isPending}>
          {mutation.isPending ? "Đang tạo…" : "Tạo lô hàng"}
        </Button>
      </div>
    </form>
  );
}

export default function ShipmentsPage() {
  const location = useLocation();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<"" | ShipmentStatus>("");
  const [showForm, setShowForm] = useState(false);
  const query = search.trim().toLocaleLowerCase("vi");

  const shipmentsQuery = useQuery({
    queryKey: ["shipments"],
    queryFn: () => api.listShipments(),
  });

  const shipments = useMemo(() => shipmentsQuery.data?.filter((item) =>
    (!status || item.status === status) &&
    (!query || item.code.toLocaleLowerCase("vi").includes(query) ||
      item.customer_name?.toLocaleLowerCase("vi").includes(query))
  ), [shipmentsQuery.data, query, status]);

  useEffect(() => {
    if (location.hash === "#danh-sach-lo-hang") {
      document.getElementById("danh-sach-lo-hang")?.scrollIntoView();
    }
  }, [location.key, location.hash]);

  function openCreateForm() {
    if (showForm) document.querySelector<HTMLInputElement>("#tao-lo-hang input")?.focus();
    else setShowForm(true);
  }

  return (
    <>
      <ShipmentHero
        search={search}
        onSearchChange={setSearch}
        onSearch={() => {
          const list = document.getElementById("tieu-de-lo-hang");
          list?.focus({ preventScroll: true });
          list?.scrollIntoView();
        }}
        onCreate={openCreateForm}
      />
      <Section id="danh-sach-lo-hang" tone="parchment" className="shipment-list-section !pt-7">
        <Container width="content">
          <div id="tieu-de-lo-hang" tabIndex={-1}>
            <PageHeader
              title="Danh sách lô hàng"
              subtitle="Theo dõi và xử lý chứng từ nhập khẩu theo từng lô hàng."
              actions={
                <Button variant="primary" onClick={() => setShowForm((v) => !v)}>
                  {showForm ? "Đóng" : "Tạo lô hàng"}
                </Button>
              }
            />
          </div>

          {showForm && <CreateShipmentForm onDone={() => setShowForm(false)} />}

          <div role="group" aria-label="Lọc theo trạng thái" className="flex flex-wrap items-center gap-2">
            {STATUS_OPTIONS.map((opt) => (
              <Chip key={opt.value || "all"} active={status === opt.value} onClick={() => setStatus(opt.value)}>
                {opt.label}
              </Chip>
            ))}
          </div>

          <div className="mt-6">
            {shipmentsQuery.isPending ? (
              <div className={`${CARD} flex items-center justify-center px-6 py-20`}>
                <Spinner />
              </div>
            ) : shipmentsQuery.isError ? (
              <Callout tone="critical" title="Không tải được danh sách lô hàng">
                {shipmentsQuery.error.message}
              </Callout>
            ) : !shipments || shipments.length === 0 ? (
              <EmptyState
                title="Chưa có lô hàng nào"
                description={
                  query || status
                    ? "Không có lô hàng phù hợp với bộ lọc hiện tại."
                    : "Tạo lô hàng đầu tiên để bắt đầu tải chứng từ."
                }
                action={
                  !query && !status ? (
                    <Button variant="primary" onClick={() => setShowForm(true)}>
                      Tạo lô hàng
                    </Button>
                  ) : undefined
                }
              />
            ) : (
              <div className={`${CARD} px-6 py-2`}>
                <Table
                  minWidth={880}
                  head={
                    <tr className="[&>th]:px-0 [&>th]:pr-3 [&>th:last-child]:pr-0">
                      <TableHeadCell>Mã lô</TableHeadCell>
                      <TableHeadCell>Khách hàng</TableHeadCell>
                      <TableHeadCell>Trạng thái</TableHeadCell>
                      <TableHeadCell align="right">Chứng từ</TableHeadCell>
                      <TableHeadCell align="right">Đã trích xuất</TableHeadCell>
                      <TableHeadCell>Thời gian tạo</TableHeadCell>
                      <TableHeadCell align="right">Xem lại</TableHeadCell>
                      <TableHeadCell>Thao tác</TableHeadCell>
                    </tr>
                  }
                >
                  {shipments.map((shipment) => (
                    <ShipmentRow key={shipment.id} shipment={shipment} />
                  ))}
                </Table>
              </div>
            )}
          </div>
        </Container>
      </Section>
    </>
  );
}

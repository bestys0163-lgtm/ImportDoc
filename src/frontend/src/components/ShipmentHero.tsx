import { useEffect, useRef, useState, type FormEvent } from "react";
import port from "../assets/logistics/port-dawn.webp";
import warehouse from "../assets/logistics/warehouse-noon.webp";
import road from "../assets/logistics/road-night.webp";
import portThumb from "../assets/logistics/port-dawn-thumb.webp";
import warehouseThumb from "../assets/logistics/warehouse-noon-thumb.webp";
import roadThumb from "../assets/logistics/road-night-thumb.webp";

const scenes = [
  {
    period: "dawn",
    timeLabel: "Buổi sáng",
    label: "Quản lý lô hàng",
    title: ["Quản lý", "lô hàng"],
    image: port,
    thumbnail: portThumb,
    description: "Theo dõi hồ sơ nhập khẩu từ lúc nhận chứng từ đến khi xuất tờ khai.",
  },
  {
    period: "noon",
    timeLabel: "Buổi trưa",
    label: "Rà soát chứng từ",
    title: ["Rà soát", "chứng từ"],
    image: warehouse,
    thumbnail: warehouseThumb,
    description: "Đọc chứng từ, kiểm tra dữ liệu trích xuất và xem hồ sơ còn thiếu gì.",
  },
  {
    period: "night",
    timeLabel: "Buổi tối",
    label: "Xuất Excel",
    title: ["Sẵn sàng", "xuất Excel"],
    image: road,
    thumbnail: roadThumb,
    description: "Đối chiếu thông tin giữa các chứng từ và xuất dữ liệu đã rà soát.",
  },
] as const;

function prefersReducedMotion() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

export default function ShipmentHero({
  search,
  onSearchChange,
  onSearch,
  onCreate,
}: {
  search: string;
  onSearchChange: (value: string) => void;
  onSearch: () => void;
  onCreate: () => void;
}) {
  const [scene, setScene] = useState({ active: 0, outgoing: null as number | null });
  const [paused, setPaused] = useState(false);
  const [reduced, setReduced] = useState(prefersReducedMotion);
  const hero = useRef<HTMLElement>(null);
  const [inView, setInView] = useState(true);

  useEffect(() => {
    if (!hero.current || !window.IntersectionObserver) return;
    const observer = new IntersectionObserver(([entry]) => setInView(entry.isIntersecting));
    observer.observe(hero.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const media = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const syncMotion = () => setReduced(media?.matches ?? false);
    media?.addEventListener("change", syncMotion);
    return () => media?.removeEventListener("change", syncMotion);
  }, []);

  useEffect(() => {
    if (paused || reduced || !inView) return;
    let timer: number | undefined;
    const schedule = () => {
      window.clearTimeout(timer);
      if (!document.hidden) {
        timer = window.setTimeout(() => {
          setScene(({ active }) => ({ active: (active + 1) % scenes.length, outgoing: active }));
        }, 7200);
      }
    };
    schedule();
    document.addEventListener("visibilitychange", schedule);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", schedule);
    };
  }, [scene.active, paused, reduced, inView]);

  function chooseScene(index: number) {
    setScene((current) => current.active === index
      ? current
      : { active: index, outgoing: reduced ? null : current.active });
  }

  function searchShipments(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSearch();
  }

  const phase = scenes[scene.active];
  const animating = scene.outgoing !== null && !reduced;

  return (
    <section ref={hero} className="shipment-hero" aria-label="Quản lý chứng từ nhập khẩu">
      <div className="shipment-hero-scenes" aria-hidden="true">
        {scenes.map(({ image, title, period }, index) => {
          const isCurrent = scene.active === index;
          const isVisible = isCurrent || (animating && scene.outgoing === index);
          if (!isVisible) return null;
          return (
            <div
              key={period}
              className="shipment-hero-scene"
              data-period={period}
              data-current={isCurrent || undefined}
              data-entering={(isCurrent && animating) || undefined}
              onAnimationEnd={(event) => {
                if (event.target === event.currentTarget && isCurrent && animating) {
                  setScene((current) => current.active === index ? { active: index, outgoing: null } : current);
                }
              }}
            >
              <img src={image} alt="" fetchPriority={index === 0 ? "high" : "low"} />
              <p className="shipment-hero-title">
                <span>{title[0]}</span>
                <span>{title[1]}</span>
              </p>
            </div>
          );
        })}
      </div>

      <div className="shipment-hero-inner">
        <div className="shipment-hero-rail" aria-label="Góc nhìn logistics" role="group">
          {scenes.map(({ thumbnail, label, timeLabel, period }, index) => (
            <button
              type="button"
              key={period}
              aria-label={`${timeLabel} – ${label}`}
              title={timeLabel}
              aria-pressed={index === scene.active}
              onClick={() => chooseScene(index)}
            >
              <img src={thumbnail} alt="" />
            </button>
          ))}
          <span>{phase.timeLabel}</span>
          {!reduced ? (
            <button
              type="button"
              className="shipment-hero-pause"
              aria-label={paused ? "Phát chuyển cảnh" : "Tạm dừng chuyển cảnh"}
              onClick={() => setPaused((value) => !value)}
            >
              {paused ? "▷" : "Ⅱ"}
            </button>
          ) : null}
        </div>

        <p className="shipment-hero-description">{phase.description}</p>

        <form className="shipment-hero-search" aria-label="Tra cứu lô hàng" onSubmit={searchShipments}>
          <label className="shipment-hero-search-field">
            <span>Tìm theo mã lô hoặc tên khách hàng</span>
            <input
              type="search"
              value={search}
              onChange={(event) => onSearchChange(event.target.value)}
              placeholder="Nhập mã lô hoặc khách hàng"
              aria-label="Tìm kiếm lô hàng"
            />
          </label>
          <button className="shipment-hero-find" type="submit">Tìm lô</button>
          <button className="shipment-hero-create" type="button" onClick={onCreate}>Tạo lô hàng</button>
        </form>
      </div>
    </section>
  );
}

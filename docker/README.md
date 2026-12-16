# ImportDoc AI — Docker

Production-shaped, self-contained stack: API, job worker, and the built SPA served by nginx
(which also reverse-proxies `/api` so the browser only talks to one origin).

```
docker/
├── backend.Dockerfile    # FastAPI API + worker (same image, different command)
├── frontend.Dockerfile   # Vite build -> nginx
├── nginx.conf            # /api proxy, SPA fallback, upload size, caching
├── docker-compose.yml    # backend, worker, frontend, app-data volume
└── .dockerignore         # build context = repo root
```

## Run

### Chạy riêng trên máy có GPU NVIDIA

Chế độ này dùng Ollama và Qwen3.5 2B trên máy, không cần khóa API. Docker phải truy cập
được GPU NVIDIA. Trên Windows, mở Docker Desktop rồi chạy các lệnh sau từ thư mục gốc
của dự án. Cần Internet cho lần tải image và mô hình đầu tiên.

```powershell
docker compose -p importdoc-local -f docker/docker-compose.yml -f docker/ollama.yml up -d --no-deps ollama
docker compose -p importdoc-local -f docker/docker-compose.yml -f docker/ollama.yml exec ollama ollama pull qwen3.5:2b-q4_K_M
docker compose -p importdoc-local -f docker/docker-compose.yml -f docker/ollama.yml build backend frontend
docker compose -p importdoc-local -f docker/docker-compose.yml -f docker/ollama.yml up -d --no-build
```

Mở http://127.0.0.1:4014 và dùng mã đăng nhập đã cấu hình trong
`.env.importdoc-access` nếu có. Tạo lô, tải chứng từ và chọn **Xử lý chứng từ** như bình thường.
Trong Docker Desktop có thể dừng hoặc bật lại nhóm **importdoc-local**. Dữ liệu lô của
nhóm này lưu riêng trong volume **importdoc-local_app-data**. Cổng 4014 chỉ mở trên máy này.

Ollama tắt chức năng đám mây. API và worker dùng chung máy chủ Ollama trên mạng Docker.
Lần xử lý đầu tiên hoặc sau 30 phút nghỉ có thể chậm do cần nạp mô hình vào GPU.
Worker xử lý lần lượt từng tệp để tiết kiệm bộ nhớ. Nếu mô hình chưa sẵn sàng, xem
`docker compose -p importdoc-local -f docker/docker-compose.yml -f docker/ollama.yml ps`.
Khi chọn mô hình khác bằng biến `OLLAMA_MODEL`, cần tải đúng tên mô hình vào Ollama.

Kiểm tra lại số chứng từ, mã HS, số liệu theo từng dòng hàng và các bản scan khó đọc
trước khi xuất. Phần nhận diện chữ trên hình ảnh dùng Tesseract tiếng Anh. Giá trị có
trên trang vẫn có thể bị nhận nhầm cột. Chế độ cục bộ giữ các quy tắc đối chiếu và
bỏ qua bước nhờ AI tự đề xuất điền các chỉ tiêu còn thiếu.

### Chạy bản mặc định

```sh
cd docker

docker compose up -d --build
```

| Service   | Port | Notes |
|-----------|------|-------|
| frontend  | 4009 | nginx: SPA + `/api/` → `backend:8012` |
| backend   | —    | internal only; `/api/v1/health` used for healthcheck |
| worker    | —    | `python -m app.worker`, starts once the API is healthy |

State lives in the `app-data` volume (`/app/data`): SQLite DB, uploaded files, generated exports.

```sh
docker compose ps
docker compose logs -f backend worker
docker compose down
```

## Configuration

Settings resolve as **environment > `config.yml`** (see `src/backend/app/config.py`).

- `../.env` — cấu hình môi trường tùy chọn. Bản Docker mặc định dùng bộ đọc ngoại tuyến.
- `../config.yml` — cấu hình tùy chọn, được gắn ở chế độ chỉ đọc tại `/app/config.yml`.
  Nếu chưa có, tạo từ `config.example.yml`.
  ```sh
  cp ../config.example.yml ../config.yml
  ```
  If you do not want a `config.yml`, delete the volume line in `docker-compose.yml`.

| Variable | Default in compose | Purpose |
|----------|--------------------|---------|
| `IMPORTDOC_LLM_PROVIDER` | `offline` | Bộ đọc chứng từ mặc định |
| `IMPORTDOC_HTTP_PORT` | `4009` | host port for the frontend |

Paths inside the container are fixed: `DATA_DIR=/app/data/storage`,
`DATABASE_URL=sqlite+aiosqlite:////app/data/app.db`. Back them by the volume, not by a
bind mount of a host file, or SQLite's WAL files (`-wal`, `-shm`) will misbehave.

## Notes

- **Single worker.** The job worker is a separate process but shares the SQLite file; run exactly
  one `worker` replica. SQLite with WAL does not support multiple writers across containers.
- **Schema.** `create_all` runs on every start and only adds nullable columns. There is no
  migration step; keep backups of `app-data` before upgrading images.
- **Non-root.** The backend runs as UID 10001; the image pre-creates `/app/data` with matching
  ownership so a fresh named volume works. A pre-populated bind mount must be writable by that UID
  (e.g. `chown -R 10001:10001 ./data`).
- **Proxy timeouts.** nginx allows up to 300 s and streams responses unbuffered, since extraction
  and xlsx export can be slow; uploads are capped at 64 MB.
- **Build context** is the repository root (`context: ..`) so both images see the backend package
  and the frontend sources; `.dockerignore` trims tests, node_modules, `.venv` and local data.

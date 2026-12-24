# Phân loại hoa Iris bằng các kernel SVM

This Iris classifier always predicts with a separately saved main SVM model. Linear, RBF, Polynomial, Sigmoid are optional comparison models.

## Nội dung

- Nhập bốn đặc trưng của hoa: chiều dài và chiều rộng đài hoa, chiều dài và chiều rộng cánh hoa.
- The main SVM always predicts; select any of four kernels to compare additional results.
- Đăng nhập nội bộ bằng tên đăng nhập và mật khẩu, hoặc dự đoán với tư cách khách mà không lưu lịch sử.
- Lưu/xem lịch sử dự đoán theo tài khoản.
- Tìm hiểu dữ liệu Iris, quy trình học máy và các kernel SVM trên giao diện.

## Main model and optional comparison kernels

The main model is stored as `model/iris_svm_model.pkl`. The table below lists optional comparison models; each uses a `StandardScaler` pipeline.

| Mã mô hình | Kernel | Mô tả ngắn |
| --- | --- | --- |
| `svm_linear` | Linear | Tạo ranh giới phân lớp tuyến tính. |
| `svm_rbf` | RBF | Tạo ranh giới phi tuyến dựa trên khoảng cách RBF. |
| `svm_poly` | Polynomial | Tạo ranh giới dựa trên đa thức bậc 3. |
| `svm_sigmoid` | Sigmoid | Dùng hàm sigmoid để tạo ranh giới phân lớp. |

Các chỉ số được in khi huấn luyện dùng tập kiểm tra 20% với chia phân tầng và `random_state=42`. Sau bước đánh giá, mỗi mô hình được huấn luyện lại trên toàn bộ 150 mẫu Iris và lưu trong `model/`.

## Công nghệ

- Python, scikit-learn, NumPy, joblib
- FastAPI và Uvicorn
- SQLAlchemy với SQLite, SQL Server hoặc PostgreSQL
- HTML, CSS và JavaScript thuần cho frontend

## Yêu cầu

- Python 3.10 trở lên
- Trình duyệt web hiện đại
- Git (nếu tải dự án bằng Git)

## Cài đặt và chạy

### 1. Cài thư viện Python

Mở terminal tại thư mục gốc dự án:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Tạo hoặc cập nhật các mô hình

Các tệp model đã huấn luyện có sẵn trong `model/`. Để huấn luyện lại và tính các chỉ số trên tập kiểm tra:

```powershell
.venv\Scripts\python.exe -m backend.train_models
```

This command replaces the four optional comparison model files in `model/`.

### 3. Khởi chạy API

Sao chép `.env.example` thành `.env` và điền URL PostgreSQL của môi trường
đang chạy. Dùng database riêng khi thử local; không dùng URL production.
File `.env` được Git bỏ qua.

```env
DATABASE_URL=postgresql://USER:PASSWORD@HOST:PORT/DATABASE
IRIS_SESSION_SECRET=<secret ngẫu nhiên riêng cho backend>
```

Không chia sẻ URL này vì nó chứa thông tin đăng nhập. Khi file `.env` đã được
cấu hình, khởi chạy API bằng:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --reload
```

API chạy tại `http://127.0.0.1:8000`. Tài liệu tương tác của API có tại `http://127.0.0.1:8000/docs`.

Backend chỉ hỗ trợ PostgreSQL và sẽ báo lỗi rõ ràng nếu `DATABASE_URL` chưa được cấu hình.

Tạo giá trị riêng cho `IRIS_SESSION_SECRET` bằng `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
Chỉ lưu secret ở backend (trong môi trường Render hoặc cấu hình local), không đưa vào frontend.
Để thử local, đặt `DATABASE_URL` trong terminal trỏ tới một database PostgreSQL dành riêng cho kiểm thử;
biến môi trường trong terminal ưu tiên hơn tệp cấu hình local.

Backend tạo thêm bảng `login_sessions` để xác minh và thu hồi phiên. Không xóa
hay sửa người dùng và lịch sử cũ; cột `auth0_sub` nếu đã tồn tại được giữ nguyên
trong database nhưng không còn được ứng dụng sử dụng hoặc tạo mới.

### 4. Khởi chạy giao diện web

Phục vụ thư mục `frontend/` bằng một máy chủ web tĩnh. Ví dụ, mở terminal thứ hai tại thư mục gốc dự án:

```powershell
python -m http.server 5500 --directory frontend
```

Mở `http://localhost:5500`. Khi chạy trên `localhost` hoặc `127.0.0.1`, frontend gọi API tại `http://localhost:8000`.

### Kiểm thử truy cập

Với cụm PostgreSQL kiểm thử tại `127.0.0.1:55439`, tạo database `iris_access_test`
cho role `iris_local`. Kiểm thử này không dùng URL từ `.env`.

```powershell
.\.venv\Scripts\python.exe -m pip install httpx
$env:IRIS_TEST_DATABASE_URL = "postgresql://iris_local@127.0.0.1:55439/iris_access_test"
.\.venv\Scripts\python.exe -m unittest backend.test_access -v
```

## HIEU ID và dữ liệu tập trung (DA1)

- `SSO_ENABLED=false` (mặc định): giữ đăng nhập nội bộ, `DATABASE_URL` và lịch sử cũ.
- `SSO_ENABLED=true`: chỉ dùng HIEU ID và các bảng trong schema `iris`. Không đọc, tạo bảng hoặc ghi vào database cũ. Lịch sử cũ không tự di chuyển.
- Khách vẫn dự đoán mà không gửi cookie xác thực hoặc ghi lịch sử. Thành viên lưu dự đoán đơn theo UUID của `auth.users`. CSV giữ nguyên hành vi trước đây: không ghi vào lịch sử database.

### Thiết lập Supabase

1. Chạy [migration 001](migrations/001_iris_supabase.sql) bằng quyền quản trị trong SQL Editor khi sẵn sàng. Không chạy migration bằng role API. Tạo mật khẩu riêng cho `iris_app_runtime` bằng công cụ quản trị được phép (ví dụ `\password iris_app_runtime` trong psql); không lưu mật khẩu vào SQL hoặc Git.
2. Điền `SUPABASE_DATABASE_URL` bằng URL PostgreSQL của role đó, không dùng URL của `postgres` hay role quản trị. Với [Supavisor session pooler](https://supabase.com/docs/guides/database/connecting-to-postgres), dùng tên `iris_app_runtime.<project-ref>` và cổng 5432. Dùng TLS, ưu tiên `sslmode=verify-full` với CA theo cấu hình kết nối. Nếu migration, RLS hoặc quyền runtime không đúng, API dừng ở bước khởi động.
3. Điền `SUPABASE_URL`, `SSO_CLIENT_ID`, `SSO_CLIENT_SECRET` của OAuth client **DA1**, `SSO_REDIRECT_URI=http://localhost:8001/auth/sso/callback`, `SSO_FRONTEND_URL=http://localhost:5501`, và secret ngẫu nhiên riêng `IRIS_SESSION_SECRET`. Bật `SSO_ENABLED=true` sau khi hoàn thành cấu hình; giữ nguyên `DATABASE_URL` để có thể quay lại chế độ cũ.
4. Cổng HIEU ID phải phục vụ `/oauth/consent` theo [luồng OAuth của Supabase](https://supabase.com/docs/guides/auth/oauth-server/oauth-flows). Nút **Đăng ký** của Iris bắt đầu cùng yêu cầu OAuth và chuyển sang cổng; cổng cần có lựa chọn đăng ký và giữ `authorization_id` qua bước xác minh email. Nếu discovery không công bố `prompt=create`, Iris không ép nhà cung cấp mở màn hình đăng ký riêng.

Phiên Iris nằm trong cookie HttpOnly riêng, không chứa token Supabase; backend chỉ dùng ID token đã xác minh. Phiên hết hạn không muộn hơn ID token tại callback. **Thoát** chỉ thu hồi phiên Iris, không đăng xuất khỏi HIEU ID.

### Chạy local và triển khai Render

Chạy lần lượt trong hai terminal, từ thư mục gốc:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8001 --no-access-log
```

```powershell
.\.venv\Scripts\python.exe -m http.server 5501 --bind 127.0.0.1 --directory frontend
```

Mở http://localhost:5501/login-form.html. Dùng **localhost** nhất quán cho Iris, callback và HIEU ID khi thử SSO.

Trên Render, cách đơn giản để dùng cookie mà không phụ thuộc cookie bên thứ ba là phục vụ giao diện có sẵn tại `/app/` trên **cùng origin API**. Đặt `SSO_FRONTEND_URL=https://<api-host>/app` và `SSO_REDIRECT_URI=https://<api-host>/auth/sso/callback`; đăng ký callback HTTPS chính xác với OAuth client DA1 và thêm các biến như trên vào backend. Giữ `PORT` động trong lệnh khởi động, có thể thêm `--no-access-log` để không ghi query callback. Khi dùng SSO, chia sẻ URL `https://<api-host>/app/login-form.html` thay cho frontend tĩnh khác site.

### Kiểm thử SSO không cần Supabase thật

Trong PostgreSQL **local dành riêng cho kiểm thử** tại `127.0.0.1:55439`, dùng role quản trị test `iris_local` và database `iris_sso_test`. Tạo schema thử `auth` và bảng tối thiểu `auth.users(id uuid PRIMARY KEY)`, rồi chạy migration 001 vào database này. Role runtime test `iris_app_runtime` phải kết nối được tới cụm local. Bài kiểm thử tạo nhà cung cấp OIDC giả lập và dữ liệu người dùng giả; chạy riêng với bộ test chế độ cũ:

```powershell
$env:IRIS_TEST_SSO_ADMIN_URL = "postgresql://iris_local@127.0.0.1:55439/iris_sso_test"
.\.venv\Scripts\python.exe -m unittest backend.test_sso -v
```

## Prediction API

`POST /predict` always runs the separately saved main SVM model. Optional comparison kernels are supplied in `kernels`; an empty list still returns the main prediction.

```json
{
  "kernels": ["linear", "rbf", "polynomial"],
  "sepal_length": 5.1,
  "sepal_width": 3.5,
  "petal_length": 1.4,
  "petal_width": 0.2
}
```

The response contains `main_result`, `main_prediction_time_ms`, `comparison_results`, and `comparison_times_ms`. `comparison_results` and `comparison_times_ms` are empty objects when no comparison kernels are selected. Pass the bearer token returned by `POST /login` to save the main prediction to the signed-in member's history. Requests without credentials can predict without saving; invalid or expired credentials return HTTP 401. Client-supplied user IDs do not authorize requests.

`POST /predict/batch` accepts up to 500 samples for guests and members. Batch results are not written to history; the frontend only restores batch state for a verified member within the same tab. The API allows 60 single predictions and 10 batch requests per minute per client IP per worker.

`GET /session` verifies the signed eight-hour session. `POST /logout` revokes it, and changing a password revokes all sessions for that member. History endpoints require the bearer token and reject access to any other account.

`GET /evaluation` reports the fixed 80/20 holdout metrics and five-fold stratified CV separately. CV uses only the 120 training samples; the 30-sample holdout remains reserved for the holdout table and confusion matrices.

## Cấu trúc thư mục

```text
backend/       FastAPI, database access, model training and model evaluation
frontend/      Giao diện web, JavaScript, CSS, các phần HTML và hình ảnh
model/         Main SVM model and four optional comparison models
reports/       Hình trực quan hóa dữ liệu
eda.py         Phân tích khám phá dữ liệu Iris
visualize.py   Tạo biểu đồ dữ liệu
requirements.txt
```

## Dữ liệu

Dự án sử dụng bộ Iris có sẵn trong scikit-learn (`sklearn.datasets.load_iris`): 150 mẫu, 4 đặc trưng số và 3 lớp (`setosa`, `versicolor`, `virginica`).

## Ghi chú

- Thông tin cấu hình cơ sở dữ liệu được đọc từ biến môi trường `DATABASE_URL`.
- Các chỉ số được ghi trong giao diện là kết quả của lần đánh giá trên tập chia cố định; kết quả có thể thay đổi nếu thay dữ liệu hoặc tham số huấn luyện.

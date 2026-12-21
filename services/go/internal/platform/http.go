package platform

import (
	"encoding/json"
	"io"
	"net/http"

	"github.com/google/uuid"
)

func Read(w http.ResponseWriter, r *http.Request, dst any, limit int64) bool {
	d := json.NewDecoder(http.MaxBytesReader(w, r.Body, limit))
	d.DisallowUnknownFields()
	return d.Decode(dst) == nil && d.Decode(new(any)) == io.EOF
}

func JSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "private, no-store")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(v)
}

func Fail(w http.ResponseWriter, status int) {
	codes := map[int]string{401: "login_required", 403: "forbidden", 404: "not_found", 409: "conflict", 413: "too_large", 422: "invalid_input", 429: "busy", 503: "unavailable"}
	if status == 429 {
		w.Header().Set("Retry-After", "2")
	}
	JSON(w, status, map[string]any{"code": codes[status], "request_id": uuid.NewString(), "detail": map[int]string{401: "请重新登录", 403: "无操作权限", 404: "不存在或无权访问", 409: "目标、内容或操作状态已变化，请核对", 413: "文件超过限制", 422: "请检查文件格式、大小、摘要和登记字段", 429: "请稍后重试", 503: "服务暂不可用，请核对原操作"}[status], "retryable": status == 429 || status == 503})
}

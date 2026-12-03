package main

import (
	"bytes"
	"encoding/json"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestSaltHashToken(t *testing.T) {
	t1 := SaltHashToken("alice@example.com", "salt_a", "EMA_")
	t2 := SaltHashToken("alice@example.com", "salt_a", "EMA_")
	t3 := SaltHashToken("alice@example.com", "salt_b", "EMA_")

	if t1 != t2 {
		t.Fatalf("expected deterministic hash, got %s vs %s", t1, t2)
	}
	if t1 == t3 {
		t.Fatalf("expected different salts to produce different tokens, got %s", t1)
	}
	if !strings.HasPrefix(t1, "EMA_") {
		t.Fatalf("expected prefix EMA_, got %s", t1)
	}
	if len(t1) != len("EMA_")+10 {
		t.Fatalf("expected 10-char hex suffix, got %s", t1)
	}
	if strings.Contains(t1, "alice") {
		t.Fatalf("token must not expose raw input: %s", t1)
	}
}

func TestHealthEndpoint(t *testing.T) {
	cfg := StreamerConfig{
		Port:         "8080",
		PythonEngine: "http://synthethic-engine:8000",
		Salt:         "test_salt",
		WorkerCount:  4,
	}
	mux := newMux(cfg)

	req := httptest.NewRequest(http.MethodGet, "/health", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected status 200, got %d", rec.Code)
	}

	var payload map[string]interface{}
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("failed to decode health JSON: %v", err)
	}
	if payload["status"] != "healthy" {
		t.Fatalf("expected healthy status, got %v", payload["status"])
	}
	if payload["engine"] != cfg.PythonEngine {
		t.Fatalf("expected engine %s, got %v", cfg.PythonEngine, payload["engine"])
	}
}

func TestStreamIngestEndpoint(t *testing.T) {
	cfg := StreamerConfig{
		Port:         "8080",
		PythonEngine: "http://localhost:8000",
		Salt:         "test_salt",
		WorkerCount:  4,
	}
	mux := newMux(cfg)

	// Method check
	getReq := httptest.NewRequest(http.MethodGet, "/stream/ingest", nil)
	getRec := httptest.NewRecorder()
	mux.ServeHTTP(getRec, getReq)
	if getRec.Code != http.StatusMethodNotAllowed {
		t.Fatalf("expected 405 for GET /stream/ingest, got %d", getRec.Code)
	}

	// Valid CSV multipart upload
	var body bytes.Buffer
	writer := multipart.NewWriter(&body)
	part, err := writer.CreateFormFile("file", "patients.csv")
	if err != nil {
		t.Fatalf("failed to create form file: %v", err)
	}
	csvPayload := "patient_id,email,age,systolic_bp\nP1,a@example.com,34,118\nP2,b@example.com,52,134\nP3,c@example.com,41,122\n"
	if _, err := part.Write([]byte(csvPayload)); err != nil {
		t.Fatalf("failed to write csv payload: %v", err)
	}
	if err := writer.Close(); err != nil {
		t.Fatalf("failed to close multipart writer: %v", err)
	}

	req := httptest.NewRequest(http.MethodPost, "/stream/ingest", &body)
	req.Header.Set("Content-Type", writer.FormDataContentType())
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected status 200, got %d: %s", rec.Code, rec.Body.String())
	}

	var resp IngestResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatalf("failed to parse ingest response: %v", err)
	}
	if resp.Status != "stream_processed" {
		t.Fatalf("expected stream_processed, got %s", resp.Status)
	}
	if resp.ProcessedRows != 3 {
		t.Fatalf("expected 3 processed rows, got %d", resp.ProcessedRows)
	}
	if resp.MaskedCols != 2 {
		t.Fatalf("expected 2 masked PII columns (patient_id, email), got %d", resp.MaskedCols)
	}
}

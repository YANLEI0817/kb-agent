package com.enterprise.kb.gateway.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import java.util.List;
import java.util.Map;

/** I2/I3/I4 相关 DTO（字段与 Python /internal/ingest|retrieve|docs 对齐）。 */
public final class DocumentDtos {

    private DocumentDtos() {
    }

    /** Python IngestRequest：docId? text? meta{} documents?。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record IngestRequest(
            String docId,
            String text,
            Map<String, Object> meta,
            List<Map<String, Object>> documents) {

        public static IngestRequest text(String docId, String text, Map<String, Object> meta) {
            return new IngestRequest(docId, text, meta == null ? Map.of() : meta, null);
        }
    }

    /** Python results[] 明细项（增量：追加 parserInfo，旧响应无该字段时为 null）。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record IngestResult(
            String docId,
            boolean ok,
            int chunkCount,
            boolean duplicate,
            String reason,
            Map<String, Object> parserInfo) {
    }

    /** Python ingest data：docId/chunkCount/duplicate/results（增量：追加 parserInfo）。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record IngestResponse(
            String docId,
            int chunkCount,
            boolean duplicate,
            List<IngestResult> results,
            Map<String, Object> parserInfo) {
    }

    /** Python RetrieveRequest：query + topK。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record RetrieveRequest(String query, Integer topK) {
    }

    /** Python chunk.to_dict()：无 score 字段时 Jackson 使用默认值 0。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record ChunkResponse(
            String chunkId,
            String docId,
            String text,
            String source,
            String title,
            Map<String, Object> locator,
            String contentHash,
            double score) {
    }

    /** Python retrieve data：chunks/count/clamped。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record RetrieveResponse(
            List<ChunkResponse> chunks,
            int count,
            boolean clamped) {
    }

    /** 文档元信息（GET /api/v1/docs 列表项）。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record DocSummary(
            String docId,
            String title,
            String source,
            String contentHash,
            int chunkCount,
            String createdAt) {
    }

    /** 文档列表响应。 */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record DocListResponse(
            List<DocSummary> docs,
            int count) {
    }
}

package com.enterprise.kb.gateway.client;

import com.enterprise.kb.gateway.dto.AgentDtos.AgentInvokeRequest;
import com.enterprise.kb.gateway.dto.AgentDtos.AgentInvokeResponse;
import com.enterprise.kb.gateway.dto.AgentDtos.HealthView;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatEvent;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.ChunkResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.DocListResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.IngestRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.IngestResponse;
import com.enterprise.kb.gateway.dto.DocumentDtos.RetrieveRequest;
import com.enterprise.kb.gateway.dto.DocumentDtos.RetrieveResponse;
import java.util.Map;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

/** Python 内部服务端口：流式 + 5 个单发方法。 */
public interface AgentClient {

    Flux<ChatEvent> streamChat(ChatRequest request, String requestId);

    Mono<IngestResponse> ingest(IngestRequest request, String requestId);

    Mono<IngestResponse> ingestFile(
            String docId, String filename, byte[] content, Map<String, String> meta, String requestId);

    Mono<RetrieveResponse> retrieve(RetrieveRequest request, String requestId);

    Mono<ChunkResponse> chunk(String docId, String chunkId, String requestId);

    Mono<AgentInvokeResponse> invoke(AgentInvokeRequest request, String requestId);

    Mono<HealthView> health(String requestId);

    /** 文档列表（Python /internal/docs）。 */
    Mono<DocListResponse> listDocs(String requestId);

    /** MCP 工具声明列表（Python /internal/tools/list）。 */
    Mono<Map<String, Object>> tools(String requestId);

    /** 热加载 MCP 工具声明（Python /internal/tools/reload）。 */
    Mono<Map<String, Object>> reloadTools(String requestId);
}

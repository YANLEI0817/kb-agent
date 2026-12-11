package com.enterprise.kb.gateway.controller;

import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.dto.ChatDtos.ChatRequest;
import com.enterprise.kb.gateway.service.ChatService;
import org.springframework.http.MediaType;
import org.springframework.http.codec.ServerSentEvent;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Flux;


/** I1：SSE 流式问答。 */
@RestController
public class ChatController {

    private final ChatService chatService;

    public ChatController(ChatService chatService) {
        this.chatService = chatService;
    }

    @PostMapping(value = "/api/v1/chat/stream", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
    public Flux<ServerSentEvent> streamChat(
            @RequestBody ChatRequest request, ServerWebExchange exchange) {
        String requestId = exchange.getAttributeOrDefault(
                ApiTypes.ATTR_REQUEST_ID, ApiTypes.newRequestId());
        return chatService.chat(request, request.sessionId(), requestId);
    }
}

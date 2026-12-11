package com.enterprise.kb.gateway.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import java.util.List;
import java.util.Map;

/** I5/I6/I7 相关 DTO（字段与 Python /internal/agent/invoke、health 对齐）。 */
public final class AgentDtos {

    private AgentDtos() {
    }

    /**
     * I5 Agent 调用请求。
     *
     * <p>增量（D3-02 可观测/可复跑）：追加 {@code faultInject}，使网关能把故障注入
     * 原样透传给 Python 的 {@code /internal/agent/invoke}。该字段**仅用于测试**，
     * 正常业务请求不带（缺省为 null，Python 侧按空列表处理）。白名单校验由 Python
     * 完成（ticket_create / db_query / retrieve / knowledge_retrieve / all），
     * 网关只做透传，不改变业务语义。
     */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record AgentInvokeRequest(String question, String sessionId, List<String> faultInject) {
    }

    /**
     * Python AgentResult.to_dict()。
     *
     * <p>增量（D3-01/D3-02）：追加 intentConfidence / routingDecision / rerouteCount /
     * totalAttempts。使用包装类型，旧版 Python 未返回这些字段时为 null（不伪装成 0），
     * 且 {@code retryCount} 语义保持不变（首个工具的重试次数，上限 1）。
     */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record AgentInvokeResponse(
            String route,
            String answer,
            Object result,
            List<String> citationIds,
            boolean degraded,
            int retryCount,
            String toolName,
            String agentCallId,
            String errorCode,
            Double intentConfidence,
            String routingDecision,
            Integer rerouteCount,
            Integer totalAttempts) {
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    public record TokenRequest(String appId, String secret) {
    }

    @JsonIgnoreProperties(ignoreUnknown = true)
    public record TokenResponse(String accessToken, long expiresIn) {
    }

    /** 自签 Token 校验后的载荷。 */
    public record Claims(String appId, long expireAtMillis) {
    }

    /**
     * Python /internal/health 的 data 字段。
     *
     * <p>增量：追加 {@code details}（memory/parser/embed 子结构），供网关健康指示器
     * 透出到 {@code /actuator/health.components.kbAgent.details}；旧版 Python 无该字段时为 null。
     */
    @JsonIgnoreProperties(ignoreUnknown = true)
    public record HealthView(
            String status,
            String mode,
            Map<String, String> providers,
            Map<String, String> adapters,
            int vectorCount,
            int toolCount,
            String timestamp,
            Map<String, Object> details) {
    }
}

package com.enterprise.kb.gateway.config;

import com.enterprise.kb.gateway.cache.MemoryQaCache;
import com.enterprise.kb.gateway.cache.QaCache;
import com.enterprise.kb.gateway.cache.RedisQaCache;
import com.enterprise.kb.gateway.client.AgentClient;
import com.enterprise.kb.gateway.common.ApiTypes;
import com.enterprise.kb.gateway.degradation.LocalFallbackService;
import com.enterprise.kb.gateway.dto.AgentDtos.HealthView;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.github.resilience4j.circuitbreaker.CircuitBreaker;
import io.github.resilience4j.circuitbreaker.CircuitBreakerRegistry;
import io.netty.channel.ChannelOption;
import java.time.Duration;
import java.util.Map;
import org.springframework.boot.actuate.health.Health;
import org.springframework.boot.actuate.health.ReactiveHealthIndicator;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.data.redis.core.ReactiveStringRedisTemplate;
import org.springframework.http.client.reactive.ReactorClientHttpConnector;
import org.springframework.security.config.web.server.ServerHttpSecurity;
import org.springframework.security.web.server.SecurityWebFilterChain;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Mono;
import reactor.netty.http.client.HttpClient;

/** 装配 WebClient、缓存、熔断与健康指示器。 */
@Configuration
@EnableConfigurationProperties(GatewayProperties.class)
public class AppConfig {

    @Bean
    public WebClient agentWebClient(WebClient.Builder builder, GatewayProperties properties) {
        HttpClient httpClient = HttpClient.create()
                .option(ChannelOption.CONNECT_TIMEOUT_MILLIS,
                        Math.max(50, properties.getAgent().getConnectTimeoutMs()))
                .responseTimeout(Duration.ofMillis(
                        Math.max(500, properties.getAgent().getResponseTimeoutMs())));
        return builder
                .baseUrl(properties.getAgent().getBaseUrl())
                .clientConnector(new ReactorClientHttpConnector(httpClient))
                .defaultHeader(ApiTypes.HEADER_INTERNAL_TOKEN,
                        properties.getAgent().getInternalToken())
                .build();
    }

    @Bean
    public CircuitBreaker kbAgentCircuitBreaker(CircuitBreakerRegistry registry) {
        return registry.circuitBreaker("kbAgent");
    }

    /**
     * 鉴权与限流由自定义 WebFilter 完成；Spring Security 链仅放行全部请求，
     * 避免默认的 HTTP Basic 挑战干扰 Bearer 契约。
     */
    @Bean
    public SecurityWebFilterChain gatewaySecurityFilterChain(ServerHttpSecurity http) {
        return http
                .csrf(csrf -> csrf.disable())
                .authorizeExchange(exchanges -> exchanges.pathMatchers("/**").permitAll())
                .build();
    }

    /** real 模式缓存：cache.mode=redis 时才创建（默认不创建，DESIGN §7.3）。 */
    @Bean
    @ConditionalOnProperty(prefix = "gateway", name = "cache-mode", havingValue = "redis")
    public QaCache redisQaCache(ReactiveStringRedisTemplate redis, ObjectMapper objectMapper) {
        return new RedisQaCache(redis, objectMapper);
    }

    /** 基线缓存：默认装配。 */
    @Bean
    @ConditionalOnProperty(prefix = "gateway", name = "cache-mode", havingValue = "memory",
            matchIfMissing = true)
    public QaCache memoryQaCache() {
        return new MemoryQaCache(500);
    }

    /**
     * 决策 A7：Python 不可达时 details.kbAgent.reachable=false，
     * 但 HealthIndicator 始终返回 UP，保证 /actuator/health overall status 恒 UP。
     *
     * <p>增量（D2-02 / DESIGN_INCREMENT §3.5）：Python 可达时把其
     * {@code details.memory / parser / embed} 合并进
     * {@code components.kbAgent.details}，使运维在网关侧即可观测内存阈值状态；
     * 不可达时**不追加**这些子结构（保持 v1 的 reachable=false 语义，不误报）。
     */
    @Bean
    public ReactiveHealthIndicator kbAgentHealthIndicator(
            LocalFallbackService fallbackService, AgentClient agentClient) {
        return () -> fallbackService.reachable()
                .flatMap(reachable -> reachable
                        ? agentClient.health("req_health_" + System.currentTimeMillis())
                                .timeout(Duration.ofMillis(800))
                                .map(view -> buildAgentHealth(true, view))
                                .onErrorReturn(buildAgentHealth(true, null))
                        : Mono.just(buildAgentHealth(false, null)))
                .onErrorReturn(buildAgentHealth(false, null));
    }

    /** 构造 kbAgent 健康详情：reachable/status 恒在，details 子结构按需追加。 */
    private static Health buildAgentHealth(boolean reachable, HealthView view) {
        Health.Builder builder = Health.up()
                .withDetail("reachable", reachable)
                .withDetail("status", reachable ? "UP" : "DOWN");
        Map<String, Object> details = view == null ? null : view.details();
        if (details != null) {
            for (String key : new String[] {"memory", "parser", "embed"}) {
                Object value = details.get(key);
                if (value != null) {
                    builder.withDetail(key, value);
                }
            }
        }
        return builder.build();
    }
}

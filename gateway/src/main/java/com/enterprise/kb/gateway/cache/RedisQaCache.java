package com.enterprise.kb.gateway.cache;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.Optional;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.redis.core.ReactiveStringRedisTemplate;
import reactor.core.publisher.Mono;

/**
 * real 模式 Redis 缓存。
 *
 * <p>由 AppConfig 的 @ConditionalOnProperty(cache.mode=redis) Bean 方法实例化，
 * 默认不创建，基线环境无需 Redis 即可启动（DESIGN §7.3）。
 */
public class RedisQaCache implements QaCache {

    private static final Logger LOG = LoggerFactory.getLogger(RedisQaCache.class);
    private static final String KEY_PREFIX = "gw:";
    private static final String VERSION = KEY_PREFIX + "kb:version";

    private final ReactiveStringRedisTemplate redis;
    private final ObjectMapper objectMapper;

    public RedisQaCache(ReactiveStringRedisTemplate redis, ObjectMapper objectMapper) {
        this.redis = redis;
        this.objectMapper = objectMapper;
    }

    @Override
    public Mono<String> scopedKey(String key) {
        return redis.opsForValue().get(VERSION).defaultIfEmpty("0")
                .map(version -> version + ":" + key);
    }

    @Override
    public Mono<Void> advanceVersion() {
        return redis.opsForValue().increment(VERSION).then();
    }

    @Override
    public Mono<Optional<CachedAnswer>> get(String key) {
        return redis.opsForValue().get(KEY_PREFIX + key)
                .flatMap(json -> {
                    try {
                        return Mono.just(Optional.of(objectMapper.readValue(json, CachedAnswer.class)));
                    } catch (Exception exception) {
                        LOG.warn("redis.cache.deserialize.error {}", exception.getMessage());
                        return Mono.just(Optional.<CachedAnswer>empty());
                    }
                })
                .defaultIfEmpty(Optional.empty())
                .onErrorReturn(Optional.empty());
    }

    @Override
    public Mono<Void> put(String key, CachedAnswer value) {
        try {
            String json = objectMapper.writeValueAsString(value);
            return redis.opsForValue().set(KEY_PREFIX + key, json, java.time.Duration.ofMinutes(30)).then();
        } catch (Exception exception) {
            LOG.warn("redis.cache.serialize.error {}", exception.getMessage());
            return Mono.empty();
        }
    }
}

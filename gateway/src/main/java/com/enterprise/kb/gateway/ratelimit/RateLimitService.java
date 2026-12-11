package com.enterprise.kb.gateway.ratelimit;

import com.enterprise.kb.gateway.config.GatewayProperties;
import java.util.concurrent.ConcurrentHashMap;
import org.springframework.stereotype.Service;

/** 按 appId 的内存令牌桶（单机单副本，DESIGN U6）。 */
@Service
public class RateLimitService {

    private final ConcurrentHashMap<String, Bucket> buckets = new ConcurrentHashMap<>();
    private final int capacity;
    private final double refillPerSecond;

    public RateLimitService(GatewayProperties properties) {
        this.capacity = Math.max(1, properties.getRateLimit().getCapacity());
        double refill = properties.getRateLimit().getRefillPerSecond();
        this.refillPerSecond = refill > 0 ? refill : 1.0;
    }

    /** 获取一个令牌；耗尽返回 false。 */
    public boolean tryAcquire(String appId) {
        String key = appId == null || appId.isBlank() ? "anonymous" : appId;
        Bucket bucket = buckets.computeIfAbsent(key, ignored -> new Bucket(capacity));
        return bucket.tryAcquire(capacity, refillPerSecond);
    }

    /** 当前可用令牌数（供诊断/测试）。 */
    public double availableTokens(String appId) {
        Bucket bucket = buckets.get(appId == null ? "anonymous" : appId);
        return bucket == null ? capacity : bucket.tokens();
    }

    private static final class Bucket {
        private double tokens;
        private long lastRefillNanos;

        private Bucket(double initialTokens) {
            this.tokens = initialTokens;
            this.lastRefillNanos = System.nanoTime();
        }

        synchronized boolean tryAcquire(int maxTokens, double refillPerSecond) {
            long now = System.nanoTime();
            double elapsedSeconds = (now - lastRefillNanos) / 1_000_000_000.0;
            tokens = Math.min(maxTokens, tokens + elapsedSeconds * refillPerSecond);
            lastRefillNanos = now;
            if (tokens < 1.0) {
                return false;
            }
            tokens -= 1.0;
            return true;
        }

        synchronized double tokens() {
            return tokens;
        }
    }
}

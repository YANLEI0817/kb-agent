package com.enterprise.kb.gateway.cache;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import reactor.core.publisher.Mono;

/** 基线缓存：ConcurrentHashMap 语义 + LinkedHashMap 访问序 LRU + 容量上限。 */
public class MemoryQaCache implements QaCache {

    private final int maxEntries;
    private long version;
    private final LinkedHashMap<String, CachedAnswer> store;

    public MemoryQaCache(int maxEntries) {
        this.maxEntries = Math.max(1, maxEntries);
        this.store = new LinkedHashMap<>(16, 0.75f, true) {
            @Override
            protected boolean removeEldestEntry(Map.Entry<String, CachedAnswer> eldest) {
                return size() > MemoryQaCache.this.maxEntries;
            }
        };
    }

    @Override
    public synchronized Mono<String> scopedKey(String key) {
        return Mono.just(version + ":" + key);
    }

    @Override
    public synchronized Mono<Void> advanceVersion() {
        version++;
        store.clear();
        return Mono.empty();
    }

    @Override
    public synchronized Mono<Optional<CachedAnswer>> get(String key) {
        return Mono.just(Optional.ofNullable(store.get(key)));
    }

    @Override
    public synchronized Mono<Void> put(String key, CachedAnswer value) {
        store.put(key, value);
        return Mono.empty();
    }

    /** 当前缓存条目数（供诊断）。 */
    public synchronized int size() {
        return store.size();
    }
}

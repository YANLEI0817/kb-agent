package com.enterprise.kb.gateway.auth;

import com.enterprise.kb.gateway.common.ApiTypes.ApiResponse;
import com.enterprise.kb.gateway.dto.AgentDtos.TokenRequest;
import com.enterprise.kb.gateway.dto.AgentDtos.TokenResponse;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;
import reactor.core.publisher.Mono;

/** I6：鉴权取 Token。 */
@RestController
public class AuthController {

    private final AuthService authService;

    public AuthController(AuthService authService) {
        this.authService = authService;
    }

    @PostMapping(value = "/api/v1/auth/token", consumes = "application/json")
    public Mono<ApiResponse<TokenResponse>> issueToken(@RequestBody TokenRequest request) {
        return Mono.fromSupplier(() -> authService.issue(request.appId(), request.secret()));
    }
}

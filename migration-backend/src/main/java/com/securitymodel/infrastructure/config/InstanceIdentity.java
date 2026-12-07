package com.securitymodel.infrastructure.config;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.util.StringUtils;

import java.util.UUID;

/** Stable per-process identity used by export leases, relay leadership and evidence logs. */
@Component
public class InstanceIdentity {

    private final String id;

    public InstanceIdentity(@Value("${security-model.instance.id:}") String configured) {
        this.id = StringUtils.hasText(configured) ? configured.trim() : "api-" + UUID.randomUUID();
    }

    public String id() {
        return id;
    }
}

package com.securitymodel.domain.algorithm;

import java.util.Arrays;
import java.util.Objects;
import java.util.Optional;

/** Implementations admitted to the shared VaB runtime. */
public enum VabAlgorithm {
    LDD("ldd"),
    ABL("abl"),
    DCM("dcm"),
    META_SIFT("meta-sift"),
    MI_DCM("mi-dcm"),
    SPECTRAL_SIGNATURE("spectral-signature"),
    SPECTRE("spectre"),
    TELLTALE("telltale");

    private final String implementationPath;

    VabAlgorithm(String slug) {
        this.implementationPath = "vab://pre-defense/" + slug;
    }

    public static Optional<VabAlgorithm> fromPath(String path) {
        return Arrays.stream(values())
                .filter(algorithm -> Objects.equals(algorithm.implementationPath, path))
                .findFirst();
    }
}

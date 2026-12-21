package runtimecfg

import "testing"

func TestNativeVerificationRequiresExactOptIn(t *testing.T) {
	for _, v := range []string{"", "0", "off", "on", "true", "minio-20241218-go-v7.4.0", "minio-20241218-go-v7.4.1"} {
		t.Setenv("UPLOAD_NATIVE_SHA256", v)
		if NativeSHA256() != (v == "minio-20241218-go-v7.4.1") {
			t.Errorf("unexpected native policy for %q", v)
		}
	}
}

func TestPositiveLimits(t *testing.T) {
	const name = "DOCPILOT_UNIT_TEST_LIMIT"
	t.Setenv(name, "")
	if Number(name, 7) != 7 {
		t.Fatal("fallback")
	}
	t.Setenv(name, "23")
	if Number(name, 7) != 23 || Required(name) != "23" {
		t.Fatal("override")
	}
	for _, bad := range []string{"-1", "0", "many"} {
		t.Run(bad, func(t *testing.T) {
			t.Setenv(name, bad)
			defer func() {
				if recover() == nil {
					t.Fatal("accepted invalid limit")
				}
			}()
			Number(name, 1)
		})
	}
}

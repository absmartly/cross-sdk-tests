package main

import (
	"reflect"
	"testing"

	"github.com/absmartly/go-sdk/sdk"
	"github.com/absmartly/go-sdk/sdk/jsonmodels"
)

func TestThreeArmProbeOmitsHoldoutType(t *testing.T) {
	data, err := probeData(nil, []probeHoldout{
		{621, "typed", probeHeldOutType, 0, 1, []float64{0.3, 0.3, 0.4}},
		{622, "untyped", probeHeldOutType, 0, 3, []float64{0.3, 0.3, 0.4}},
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(data.Holdouts) != 2 || data.Holdouts[0].HoldoutType != "all_full_on" || data.Holdouts[1].HoldoutType != "" {
		t.Fatalf("holdout types: %+v", data.Holdouts)
	}
	if err := holdoutArmsBattery(); err != nil {
		t.Fatal(err)
	}
}

func TestSwitchbackProjectionRetainsAllFlags(t *testing.T) {
	baseline := jsonmodels.Exposure{Id: 521, Name: "sb_agree", Unit: "unit_serving", Variant: 3,
		Assigned: true, Eligible: true}
	want := switchbackProbeExposure{521, "sb_agree", "unit_serving", 3, true, true, [5]bool{}}
	if got := switchbackExposure(baseline); got != want {
		t.Fatalf("baseline %+v, want %+v", got, want)
	}
	for _, flag := range []string{"Assigned", "Eligible", "Overridden", "FullOn", "Custom", "AudienceMismatch", "RuleOverride"} {
		t.Run(flag, func(t *testing.T) {
			changed := baseline
			field := reflect.ValueOf(&changed).Elem().FieldByName(flag)
			field.SetBool(!field.Bool())
			if switchbackExposure(changed) == want {
				t.Fatalf("projection discarded %s", flag)
			}
		})
	}
	if err := switchbackBattery(); err != nil {
		t.Fatal(err)
	}
}

// Every context a holdout battery creates is closed, whether the battery
// passes, fails a check, or panics (runProbe recovers the panic).
func TestHoldoutBatteriesCloseTheirContexts(t *testing.T) {
	var real = closeProbeContext
	defer func() { closeProbeContext = real }()
	var opened = 0
	var closed = []*sdk.Context{}
	closeProbeContext = func(context *sdk.Context) {
		closed = append(closed, context)
		real(context)
	}
	for _, battery := range []struct {
		name string
		run  func() error
	}{{"holdouts", holdoutsBattery}, {"holdout_arms", holdoutArmsBattery}} {
		closed = closed[:0]
		if err := battery.run(); err != nil {
			t.Fatalf("%s: %v", battery.name, err)
		}
		opened++
		if len(closed) != 1 || !closed[0].IsClosed() {
			t.Fatalf("%s: passing battery closed %d contexts (closed=%v)", battery.name, len(closed), len(closed) == 1 && closed[0].IsClosed())
		}
	}

	// A failing check and a panic still close the context.
	var realCheck = probeTreatment
	defer func() { probeTreatment = realCheck }()
	for _, mode := range []string{"fail", "panic"} {
		mode := mode
		probeTreatment = func(context *sdk.Context, experiment string) (int, error) {
			if mode == "panic" {
				panic("probe check panicked")
			}
			return -1, nil
		}
		for _, battery := range []struct {
			name string
			run  func() error
		}{{"holdouts", holdoutsBattery}, {"holdout_arms", holdoutArmsBattery}} {
			closed = closed[:0]
			if runProbe("[test]", battery.run) {
				t.Fatalf("%s/%s: the battery should not pass", battery.name, mode)
			}
			if len(closed) != 1 || !closed[0].IsClosed() {
				t.Fatalf("%s/%s: closed %d contexts", battery.name, mode, len(closed))
			}
		}
	}
	if opened != 2 {
		t.Fatalf("ran %d passing batteries", opened)
	}
}

func TestSharedVariableKeysBatteryPasses(t *testing.T) {
	if err := sharedVariableKeysBattery(); err != nil {
		t.Fatal(err)
	}
	if !sharedVariableKeysSupported() {
		t.Fatal("capability false")
	}
}

// Each check compares the value and the single exposure, so a different
// winner, a fall-through value or an extra exposure fails the battery.
func TestSharedVariableKeysCheckIsNotVacuous(t *testing.T) {
	for _, c := range svkBattery {
		var wrongWinner = c
		wrongWinner.wantId = c.experiments[1].id + c.experiments[0].id - c.wantId
		if wrongWinner.wantId == c.wantId {
			wrongWinner.wantId++
		}
		if svkCheck("test", wrongWinner) == nil {
			t.Errorf("%s: a different winner passed", c.label)
		}
		var wrongValue = c
		wrongValue.wantValue = "fall-through"
		if svkCheck("test", wrongValue) == nil {
			t.Errorf("%s: a different value passed", c.label)
		}
	}
}

// Every shared-variable-key check closes its context, whether it passes or fails.
func TestSharedVariableKeysChecksCloseTheirContexts(t *testing.T) {
	var real = closeProbeContext
	defer func() { closeProbeContext = real }()
	var closed = []*sdk.Context{}
	closeProbeContext = func(context *sdk.Context) {
		closed = append(closed, context)
		real(context)
	}
	for _, c := range svkBattery {
		for _, pass := range []bool{true, false} {
			var check = c
			if !pass {
				check.wantValue = "fall-through"
			}
			closed = closed[:0]
			if err := svkCheck("test", check); (err == nil) != pass {
				t.Fatalf("%s (pass=%v): %v", c.label, pass, err)
			}
			if len(closed) != 1 || !closed[0].IsClosed() {
				t.Fatalf("%s (pass=%v): closed %d contexts", c.label, pass, len(closed))
			}
		}
	}
}

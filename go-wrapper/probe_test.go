package main

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"reflect"
	"sync"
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
// winner, a fall-through value or a winner where nothing should win fails the battery.
func TestSharedVariableKeysCheckIsNotVacuous(t *testing.T) {
	for _, c := range svkBattery {
		var wrongWinner = c
		if c.wantId == 0 {
			wrongWinner.wantId = c.experiments[0].id
		} else {
			wrongWinner.wantId = c.experiments[1].id + c.experiments[0].id - c.wantId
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

// svkVerdict rejects each single deviation from a correct observation.
func TestSharedVariableKeysVerdictPinsEveryComparison(t *testing.T) {
	var winner = svkCase{label: "winner", wantValue: "v", wantId: 7}
	var none = svkCase{label: "none", wantValue: svkDefault}
	var good = func(c svkCase) svkObserved {
		if c.wantId == 0 {
			return svkObserved{peeked: c.wantValue, value: c.wantValue}
		}
		return svkObserved{peeked: c.wantValue, value: c.wantValue, pending: 1,
			exposures: []probeExposure{{Id: c.wantId, Variant: 1}}}
	}
	for _, c := range []svkCase{winner, none} {
		if err := svkVerdict(c, good(c)); err != nil {
			t.Fatalf("%s: correct observation rejected: %v", c.label, err)
		}
	}
	var deviations = []struct {
		label  string
		c      svkCase
		mutate func(*svkObserved)
	}{
		{"peek value", winner, func(o *svkObserved) { o.peeked = "other" }},
		{"peek exposed", winner, func(o *svkObserved) { o.peekExposures = 1 }},
		{"value", winner, func(o *svkObserved) { o.value = "other" }},
		{"pending", winner, func(o *svkObserved) { o.pending = 2 }},
		{"extra exposure", winner, func(o *svkObserved) { o.exposures = append(o.exposures, probeExposure{Id: 8, Variant: 1}) }},
		{"no exposure", winner, func(o *svkObserved) { o.exposures = nil }},
		{"other winner", winner, func(o *svkObserved) { o.exposures[0].Id = 8 }},
		{"variant", winner, func(o *svkObserved) { o.exposures[0].Variant = 0 }},
		{"no-winner exposure", none, func(o *svkObserved) { o.exposures = []probeExposure{{Id: 8, Variant: 0}} }},
		{"no-winner pending", none, func(o *svkObserved) { o.pending = 1 }},
		{"no-winner value", none, func(o *svkObserved) { o.value = "control" }},
	}
	for _, d := range deviations {
		var got = good(d.c)
		d.mutate(&got)
		if svkVerdict(d.c, got) == nil {
			t.Errorf("%s: deviation accepted", d.label)
		}
	}
}

// Matching the strict audience changes the outcome, so a check that ignored
// its attributes would pass this flipped case and fail the test.
func TestSharedVariableKeysAttributesMatter(t *testing.T) {
	for _, c := range svkBattery {
		if c.attributes == nil {
			continue
		}
		var matching = c
		matching.attributes = map[string]interface{}{"Country": "US"}
		if svkCheck("test", matching) == nil {
			t.Errorf("%s: passed with the strict audience matching", c.label)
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

	// An error return before GetVariableValue, and a panic, still close the context.
	var realPeek = probePeek
	defer func() { probePeek = realPeek }()
	for _, mode := range []string{"error", "panic"} {
		mode := mode
		probePeek = func(context *sdk.Context, key string, defaultValue interface{}) (interface{}, error) {
			if mode == "panic" {
				panic("peek panicked")
			}
			return nil, errors.New("peek failed")
		}
		closed = closed[:0]
		if runProbe("[test]", sharedVariableKeysBattery) {
			t.Fatalf("%s: the battery should not pass", mode)
		}
		if len(closed) != 1 || !closed[0].IsClosed() {
			t.Fatalf("%s: closed %d contexts", mode, len(closed))
		}
	}
}

// A peek that exposes must fail the battery: the peek's own exposures are
// counted, not just the total after GetVariableValue.
func TestSharedVariableKeysBatteryRejectsAnExposingPeek(t *testing.T) {
	var realPeek = probePeek
	defer func() { probePeek = realPeek }()
	probePeek = func(context *sdk.Context, key string, defaultValue interface{}) (interface{}, error) {
		return context.GetVariableValue(key, defaultValue)
	}
	if sharedVariableKeysBattery() == nil {
		t.Fatal("a peek that exposes passed the battery")
	}
}

// The battery keeps a case where nothing wins (scenario 340).
func TestSharedVariableKeysBatteryHasANoWinnerCase(t *testing.T) {
	for _, c := range svkBattery {
		if c.wantId == 0 {
			return
		}
	}
	t.Fatal("no case expects nothing to win")
}

// GET /capabilities must report each self-test's result as it is.
// Capability test: GET /capabilities reports every self-test result as it is.
func TestCapabilitiesReportEverySelfTestResult(t *testing.T) {
	var probes = []struct {
		once         *sync.Once
		result       *bool
		capabilities []string
	}{
		{&holdoutsOnce, &holdoutsResult, []string{"holdouts"}},
		{&holdoutArmsOnce, &holdoutArmsResult, []string{"holdout_arms"}},
		{&sharedVariableKeysOnce, &sharedVariableKeysResult, []string{"sharedVariableKeys"}},
		{&switchbackOnce, &switchbackResult, []string{"switchback", "integralFloatAttributes"}},
	}
	for _, probe := range probes {
		probe.once.Do(func() {})
	}
	defer func() {
		for _, probe := range probes {
			*probe.once = sync.Once{}
		}
	}()
	for failing := -1; failing < len(probes); failing++ {
		for i, probe := range probes {
			*probe.result = i != failing
		}
		var recorder = httptest.NewRecorder()
		newRouter().ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/capabilities", nil))
		var reported map[string]bool
		if err := json.Unmarshal(recorder.Body.Bytes(), &reported); err != nil {
			t.Fatal(err)
		}
		for i, probe := range probes {
			for _, capability := range probe.capabilities {
				if value, ok := reported[capability]; !ok || value != (i != failing) {
					t.Errorf("self-test %d failing: %s is %v", failing, capability, value)
				}
			}
		}
	}
}

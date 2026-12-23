defmodule ElixirWrapper.HoldoutSelfTestTest do
  use ExUnit.Case, async: false
  import ExUnit.CaptureLog
  import Plug.Test

  alias ElixirWrapper.{HoldoutSelfTest, Router, SwitchbackSelfTest}

  test "the holdout self-tests pass against the pinned elixir-sdk" do
    assert HoldoutSelfTest.run(:holdouts)
    assert HoldoutSelfTest.run(:holdout_arms)
  end

  test "/capabilities reports every self-test result as it is" do
    # The self-tests each capability needs; three arms need the two-arm self-test too.
    probes = %{
      "holdouts" => [{HoldoutSelfTest, :holdouts}],
      "holdout_arms" => [{HoldoutSelfTest, :holdouts}, {HoldoutSelfTest, :holdout_arms}],
      "switchback" => [{SwitchbackSelfTest, :switchback}],
      "integralFloatAttributes" => [{SwitchbackSelfTest, :switchback}]
    }

    keys = probes |> Map.values() |> Enum.concat() |> Enum.uniq()
    saved = Enum.map(keys, &{&1, :persistent_term.get(&1, :unset)})

    on_exit(fn ->
      for {key, value} <- saved do
        if value == :unset,
          do: :persistent_term.erase(key),
          else: :persistent_term.put(key, value)
      end
    end)

    for failing <- [nil | keys] do
      Enum.each(keys, &:persistent_term.put(&1, &1 != failing))
      response = conn(:get, "/capabilities") |> Router.call(Router.init([]))
      assert response.status == 200
      expected = Map.new(probes, fn {name, needs} -> {name, failing not in needs} end)
      assert Map.take(Jason.decode!(response.resp_body), Map.keys(probes)) == expected
    end
  end

  test "a probe fails closed on a failed check, an exception, an exit or a throw" do
    capture_log(fn ->
      refute HoldoutSelfTest.run(:probe, fn -> {:failed, "X", "wrong exposures"} end)
      refute HoldoutSelfTest.run(:probe, fn -> raise "boom" end)
      refute HoldoutSelfTest.run(:probe, fn -> exit(:boom) end)
      refute HoldoutSelfTest.run(:probe, fn -> throw(:boom) end)
    end)
  end

  test "concurrent cache misses run each battery once and preserve false results" do
    for {name, result} <- [{:holdouts, :ok}, {:holdout_arms, {:failed, "test", "failure"}}] do
      key = {HoldoutSelfTest, name}
      saved = :persistent_term.get(key, :unset)
      :persistent_term.erase(key)
      owner = self()
      {:ok, count} = Agent.start_link(fn -> 0 end)

      try do
        tasks = for _ <- 1..16 do
          Task.async(fn ->
            receive do: (:start -> :ok)
            HoldoutSelfTest.cached(name, fn ->
              Agent.update(count, &(&1 + 1))
              send(owner, {:battery, self()})
              receive do: (:release -> result)
            end)
          end)
        end
        Enum.each(tasks, &send(&1.pid, :start))
        assert_receive {:battery, _}, 1000
        # Keep the first battery blocked while other first callers contend.
        Process.sleep(100)
        Enum.each(tasks, &send(&1.pid, :release))
        assert Enum.map(tasks, &Task.await(&1, 5000)) == List.duplicate(result == :ok, 16)
        assert Agent.get(count, & &1) == 1
        assert HoldoutSelfTest.cached(name, fn -> flunk("cached result reran") end) == (result == :ok)
      after
        Agent.stop(count)
        if saved == :unset, do: :persistent_term.erase(key), else: :persistent_term.put(key, saved)
      end
    end
  end
end

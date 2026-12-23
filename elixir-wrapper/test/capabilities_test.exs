# Capability test: GET /capabilities reports every self-test result as it is.
defmodule ElixirWrapper.CapabilitiesTest do
  use ExUnit.Case, async: false
  import Plug.Test

  alias ElixirWrapper.{HoldoutSelfTest, Router, SwitchbackSelfTest}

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
end

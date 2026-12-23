defmodule ElixirWrapper.HealthTest do
  use ExUnit.Case, async: true
  import Plug.Test

  # The version the linked elixir-sdk declares in its own mix.exs (the image copies it to /app/elixir-sdk).
  @sdk_version (case Regex.run(~r/@version "([^"]+)"/, File.read!(Path.expand("../../elixir-sdk/mix.exs", __DIR__))) do
                  [_, version] -> version
                end)

  test "/health reports the version of the linked elixir-sdk" do
    response = conn(:get, "/health") |> ElixirWrapper.Router.call(ElixirWrapper.Router.init([]))
    assert response.status == 200
    assert %{"sdk" => "elixir", "status" => "healthy", "version" => @sdk_version} = Jason.decode!(response.resp_body)
    refute @sdk_version == "1.0.0", "the wrapper's hard-coded 1.0.0 would pass this test vacuously"
  end
end

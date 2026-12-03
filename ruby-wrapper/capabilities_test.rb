# Runs the real /capabilities handler of a Sinatra wrapper (ruby or liquid) in-process and checks
# the response, so a capability added under any spelling or built dynamically is caught. Run when
# the wrapper image is built (see the Dockerfiles), so a regression fails the lane.
# Usage: ruby capabilities_test.rb <path to the wrapper's server.rb>
require 'minitest/autorun'
require 'rack/mock'
require 'json'
require File.expand_path(ARGV.shift || 'server.rb')

set :run, false

class CapabilitiesResponseTest < Minitest::Test
  # Withheld until ruby-sdk#48 merges and the lane is pinned to its merge commit, so the required
  # gate never rests on the mutable feat/switchbacks-1.5 branch (orchestrator/expected-capabilities.json).
  WITHHELD = %w[sharedVariableKeys].freeze

  def capabilities
    response = Rack::MockRequest.new(Sinatra::Application).get('/capabilities')
    assert_equal 200, response.status
    JSON.parse(response.body)
  end

  def test_withheld_capabilities_are_not_advertised
    advertised = capabilities
    WITHHELD.each { |name| refute advertised.key?(name), "/capabilities advertises #{name}" }
  end
end

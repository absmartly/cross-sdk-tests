# Runs the real /capabilities handler of a Sinatra wrapper (ruby or liquid) in-process and checks
# the response, so a required capability dropped or set to anything but true is caught. Run when
# the wrapper image is built (see the Dockerfiles), so a regression fails the lane.
# Usage: ruby capabilities_test.rb <path to the wrapper's server.rb>
require 'minitest/autorun'
require 'rack/mock'
require 'json'
require File.expand_path(ARGV.shift || 'server.rb')

set :run, false

class CapabilitiesResponseTest < Minitest::Test
  # Required for both lanes now that they build ruby-sdk 1.5.0 at the ruby-sdk#48 merge commit
  # (orchestrator/expected-capabilities.json).
  ADVERTISED = %w[sharedVariableKeys].freeze

  def capabilities
    response = Rack::MockRequest.new(Sinatra::Application).get('/capabilities')
    assert_equal 200, response.status
    JSON.parse(response.body)
  end

  def test_required_capabilities_are_advertised
    advertised = capabilities
    ADVERTISED.each { |name| assert_equal true, advertised[name], "/capabilities does not advertise #{name}" }
  end
end

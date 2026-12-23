'use strict';

const holdoutSelfTest = require('./holdoutSelfTest');
const assignmentRulesSelfTest = require('./assignmentRulesSelfTest');
const sharedVariableKeysSelfTest = require('./sharedVariableKeysSelfTest');

// The capabilities every JavaScript-based wrapper measures against the SDK it was built with.
module.exports = async function selfTestCapabilities() {
  return {
    holdouts: await holdoutSelfTest.runHoldouts(),
    holdout_arms: await holdoutSelfTest.runHoldoutArms(),
    assignmentRules: await assignmentRulesSelfTest.runAssignmentRules(),
    semverOperators: await assignmentRulesSelfTest.runSemverOperators(),
    sharedVariableKeys: await sharedVariableKeysSelfTest.runSharedVariableKeys(),
  };
};

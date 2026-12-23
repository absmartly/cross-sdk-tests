'use strict';

const holdoutSelfTest = require('./holdoutSelfTest');
const assignmentRulesSelfTest = require('./assignmentRulesSelfTest');
const sharedVariableKeysSelfTest = require('./sharedVariableKeysSelfTest');

// The capabilities every JavaScript-based wrapper measures against the SDK it was built with.
module.exports = async function selfTestCapabilities() {
  const [holdouts, holdoutArms, assignmentRules, semverOperators, sharedVariableKeys] = await Promise.all([
    holdoutSelfTest.runHoldouts(),
    holdoutSelfTest.runHoldoutArms(),
    assignmentRulesSelfTest.runAssignmentRules(),
    assignmentRulesSelfTest.runSemverOperators(),
    sharedVariableKeysSelfTest.runSharedVariableKeys(),
  ]);
  return { holdouts, holdout_arms: holdoutArms, assignmentRules, semverOperators, sharedVariableKeys };
};

## Description
<!--- Describe your changes in detail -->

## Related Issue
<!--- Please link to the issue here: -->
Fixes #(issue)

## Motivation and Context
<!--- Why is this change required? What problem does it solve? -->

## How Has This Been Tested?
<!--- Please describe in detail how you tested your changes. -->
<!--- Include details of your testing environment, and the tests you ran to -->
<!--- see how your change affects other areas of the code, etc. -->

## Analytics
<!-- Select exactly one for every PR. Follow CODING_STANDARDS.md#track-new-visitor-features. -->
- [ ] Events added or updated.
- [ ] Not applicable.
Events: <!-- Fixed event names, comma separated. Use pageview for a new public page. -->
Trigger: <!-- When each event fires. -->
Verification: <!-- Test or manual check. -->
Coverage: <!-- Feature IDs in docs/technical/analytics-coverage.json. Add/update the contract and success/failure tests. -->
Reason: <!-- Required when not applicable. -->

## Screenshots (if appropriate):

## AI assistance

<!-- Select exactly one. Read docs/technical/engineering-standards-proposal.md#contributor-policy. -->
- [ ] This contribution includes substantive AI assistance.
- [ ] This contribution does not include substantive AI assistance.

### AI tools and use

<!-- Required when substantive AI assistance is declared. Name each tool and describe how you used it. -->

## Types of changes
<!--- What types of changes does your code introduce? Put an `x` in all the boxes that apply: -->
- [ ] Bug fix (non-breaking change which fixes an issue)
- [ ] New feature (non-breaking change which adds functionality)
- [ ] Breaking change (fix or feature that would cause existing functionality to change)
- [ ] Documentation update

## Failure to check (bug fixes and reverts)
<!--- Optional. Answer for a bug fix or a revert; delete for anything else. See docs/technical/agent-safe-lane.md#after-a-miss. -->
1. Which check missed this?
2. Can it become a static rule or test?
3. If not, what prose line gets replaced rather than appended?

## Checklist:
<!--- Go over all the following points, and put an `x` in all the boxes that apply. -->
<!--- If you're unsure about any of these, don't hesitate to ask. We're here to help! -->
- [ ] My code follows the code style of this project.
- [ ] My change requires a change to the documentation.
- [ ] I have updated the documentation accordingly.
- [ ] I have added tests to cover my changes.
- [ ] All new and existing tests passed.

## Modern Track Checklist (for new features):
- [ ] I have not imported `flux` in a new component
- [ ] If adding a new feature, I used Modern Track patterns
- [ ] New features do not create new SCSS files (use Tailwind instead)

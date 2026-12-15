# Stage 8 — interview response and outcome email automation

## Interview scheduling
- Exactly one proposed interview time.
- Bilingual Suitable / Not suitable actions.
- Candidate confirmation triggers calendar synchronization.
- Candidate decline notifies HR and allows a new proposal.
- Existing multi-slot interview links remain supported.
- Cancelled or replaced proposals invalidate related unsent invitations.
- Calendar cancellation and concurrent scheduling safeguards.

## Outcome emails
- Automatic bilingual Offer and Rejected emails after HR decisions.
- Offer requires start date/time, location and reply deadline.
- Dedicated offer response page with Accept / Decline actions.
- Expired and superseded offer links cannot be used.
- Candidate responses are recorded and HR is notified.
- Email delivery status is returned to HR.
- Obsolete status drafts are removed or superseded.

## Security and compatibility
- Offer tokens are stored as hashes.
- Raw offer email content is not stored in the outbox.
- System emails are protected against manual editing and resending.
- Private link pages use no-store and no-referrer headers.
- Uvicorn access logging is disabled to reduce token exposure.
- Database migration adds offer_responses without replacing existing data.
- Two-factor authentication functionality removed; legacy database columns retained.
- Existing admin presence indicators and session controls preserved.
- Existing AI usage report behavior preserved.
- Existing company privacy notice preserved.

## Verification
- Targeted regression tests completed.
- Final full test suite: 207 passed, 8 deprecation warnings, 71.31 seconds (exit code 0).
- Python syntax verification: all 47 Python files passed.
- JavaScript syntax verification: all 11 script blocks passed using Node.js v26.14.0 on Windows; 0 failures. Privacy page skipped because it contains no JavaScript.
- Real SMTP, PostgreSQL, OAuth and calendar integration verification pending.
- Production deployment not performed.

## Known limitations
- Failed automatic outcome emails have no dedicated resend workflow.
- Emails already handed to SMTP cannot be recalled.
- Failed calendar deletions retain event identifiers; automatic retry is not implemented.
- Browser-level verification remains pending.

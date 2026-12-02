Feature: The page in the browser

  As a person who looks after sift, I want a pretend Mac to run it on, so that
  real clicks test the page and no picture ever shows my own files.

  Scenario: The page sift serves is built from the page source in this repo
    Given the page source and the built page in this repo
    Then the built page carries the fingerprint of that source
    When one word changes in a copy of the source
    Then this check fails on the copy, and says to build the page again

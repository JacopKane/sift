Feature: The page in the browser

  As a person who looks after sift, I want a pretend Mac to run it on, so that
  real clicks test the page and no picture ever shows my own files.

  @browser
  Scenario: From the first screen to a plan, without a key
    Given the demo machine has Downloads and Desktop but no Pictures, and there is no model key
    When I open sift
    Then "Where should I look?" offers Downloads and Desktop, and not Pictures
    When I pick Downloads, which holds the project "old-site"
    Then the row "node_modules" says "rebuilds itself", its size, its age and "npm install"
    And the page says how many folders went unjudged, and why

  Scenario: The page sift serves is built from the page source in this repo
    Given the page source and the built page in this repo
    Then the built page carries the fingerprint of that source
    When one word changes in a copy of the source
    Then this check fails on the copy, and says to build the page again

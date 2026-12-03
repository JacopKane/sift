Feature: What the browser can do

  The page needs three things the survey alone does not give it: somewhere to
  collect what you have chosen, a way to see the same file twice, and a way to
  analyse a folder the server never walked.

  Background:
    Given a machine that looks like a developer's Mac

  Scenario: The browser collects things and empties them in one go
    When the browser surveys the machine
    And the browser baskets "Sites/client-app/node_modules"
    And the browser empties the basket
    Then the response says what was freed
    And "Sites/client-app/node_modules" is gone from where it was
    And the browser can undo it

  Scenario: What was reclaimed is gone from what the browser is looking at
    When the browser surveys the machine
    And the browser baskets "Sites/client-app/node_modules"
    And the browser empties the basket
    Then the plan it gets back no longer offers it
    And the map it gets back no longer draws it
    And the totals came down by what was freed
    And nothing is counted twice in what comes back

  Scenario: The browser can bin anything, and is told what it is binning
    When the browser surveys the machine
    And the browser baskets ".ssh"
    Then the basket says it cannot be replaced
    When the browser empties the basket
    Then ".ssh" is gone from where it was

  Scenario: A row that is out of date takes nothing
    Given one survey of Downloads is open in two tabs
    And I emptied the row "loose files in Downloads" in the first tab
    When I press + on that same row in the second tab
    Then sift answers that the row is out of date and to survey again
    And the basket is still empty, and "old-site" and everything else in Downloads never moved
    When I take the whole folder "old-site", as the button on an Ask answer does
    Then the whole of "old-site" is in the basket

  Scenario Outline: A tab from before the last survey does not take more than it shows
    Given a project "app" with <what is in it>
    And a tab that shows the row "<row>", which leaves "<kept>" alone
    And "<kept>" is moved away, a second tab surveys and shows "<newer row>", and "<kept>" comes back
    When I press + on that row in the first tab
    Then sift answers that the row is out of date and to survey again
    And the basket is still empty, and nothing in "app" moved
    When the second tab surveys once more, and I press + in the first tab again
    Then that row is in the basket, and emptying it leaves "<kept>" where it is

    Examples:
      | what is in it        | row                | kept             | newer row       |
      | one big film         | the rest of app    | holiday/film.iso | app             |
      | two big films        | the rest of app    | holiday/film.iso | the rest of app |
      | its own node_modules | loose files in app | node_modules     | app             |

  Scenario: The browser can ask for duplicates
    Given a file "Downloads/report.pdf" holding "quarterly numbers"
    And a file "Archive/report-final.pdf" holding "quarterly numbers"
    When the browser surveys the machine
    And the browser asks for duplicates
    Then it is told about a set of 2 identical files
    And it is told how much deleting the copies would free

  Scenario: A folder the server never walked can still be analysed
    When the browser sends a dropped folder
    Then it gets back a plan for what was dropped
    And nothing on the server's disk was read

  Scenario: A slow job does not freeze everything else
    Given 12 large files, half of them copies of the other half
    When the browser surveys the machine
    And the browser starts looking for duplicates
    And the browser asks for the page while that is still running
    Then the page comes back before the duplicate scan does

  Scenario Outline: Only sift's own page can make sift act
    Given "node_modules" is in the basket, and an earlier emptying can be undone
    When <who> asks sift to <do what>
    Then sift answers <code>
    And <what happened>

    Examples:
      | who                                               | do what                         | code | what happened                              |
      | https://other.example                             | empty the basket                | 403  | nothing moved                              |
      | https://other.example                             | undo                            | 403  | nothing came back                          |
      | https://other.example                             | survey Downloads with the model | 403  | nothing was read and no model was asked    |
      | an address that only pretends to be this computer | empty the basket                | 400  | nothing moved                              |
      | sift's own page                                   | empty the basket                | 200  | node_modules is in the Trash with its line |

  Scenario: No other website can show sift inside its own page
    When a website asks for sift's page
    Then sift tells the browser that no page may put it in a frame

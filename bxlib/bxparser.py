# --------------------------------------------------------------------
import sys
import ply.yacc

from .bxast    import *
from .bxlexer  import Lexer
from .bxerrors import Range, Reporter

# ====================================================================
# BX parser definition

class Parser:
    UNIOP = {
        '-' : 'opposite'        ,
        '~' : 'bitwise-negation',
        '!' : 'boolean-not'     ,
    }

    BINOP = {
        '+'  : 'addition'                 ,
        '-'  : 'subtraction'              ,
        '*'  : 'multiplication'           ,
        '/'  : 'division'                 ,
        '%'  : 'modulus'                  ,
        '>>' : 'arithmetic-right-shift'   ,
        '<<' : 'left-shift'               ,
        '&'  : 'bitwise-and'              ,
        '|'  : 'bitwise-or'               ,
        '^'  : 'bitwise-xor'              ,
        '&&' : 'boolean-and'              ,
        '||' : 'boolean-or'               ,
        '==' : 'cmp-equal'                ,
        '!=' : 'cmp-not-equal'            ,
        '<'  : 'cmp-lower-than'           ,
        '<=' : 'cmp-lower-or-equal-than'  ,
        '>'  : 'cmp-greater-than'         ,
        '>=' : 'cmp-greater-or-equal-than',
    }

    tokens = Lexer.tokens
    
    start = 'program'

    precedence = (
        ('left'    , 'PIPEPIPE'                ),
        ('left'    , 'AMPAMP'                  ),
        ('left'    , 'PIPE'                    ),
        ('left'    , 'HAT'                     ),
        ('left'    , 'AMP'                     ),
        ('nonassoc', 'EQEQ', 'BANGEQ'          ),
        ('nonassoc', 'LT', 'LTEQ', 'GT', 'GTEQ'),
        ('left'    , 'LTLT', 'GTGT'            ),
        ('left'    , 'PLUS', 'DASH'            ),
        ('left'    , 'STAR', 'SLASH', 'PCENT'  ),
        ('right'   , 'BANG', 'UMINUS'          ),
        ('right'   , 'UNEG'                    ),
        ('right'   , 'UADDR', 'UDEREF'         ),
    )

    def __init__(self, reporter: Reporter):
        self.lexer    = Lexer(reporter = reporter)
        self.parser   = ply.yacc.yacc(module = self)
        self.reporter = reporter

    def parse(self, program: str):
        with self.reporter.checkpoint() as checkpoint:
            ast = self.parser.parse(
                program,
                lexer    = self.lexer.lexer,
                tracking = True,
            )

            return ast if checkpoint else None

    def _position(self, p) -> Range:
        n = len(p) - 1
        return Range(
            start = (p.linespan(1)[0], self.lexer.column_of_pos(p.lexspan(1)[0])    ),
            end   = (p.linespan(n)[1], self.lexer.column_of_pos(p.lexspan(n)[1])    ),
        )

    def p_type_bool(self, p):
        """type : BOOL"""
        p[0] = Type.BOOL

    def p_type_int(self, p):
        """type : INT"""
        p[0] = Type.INT

    def p_type_ref(self, p):
        """type : AMP type
                | AMP MUT type"""
        p[0] = RefType(target = p[len(p)-1], mutable = (len(p) == 4))

    def p_name(self, p):
        """name : IDENT"""
        p[0] = Name(
            value = p[1],
            position = self._position(p)
        )

    def p_expression_var(self, p):
        """expr : name"""
        p[0] = VarExpression(
            name     = p[1],
            position = self._position(p)
        )

    def p_expression_bool(self, p):
        """expr : TRUE
                | FALSE"""
        p[0] = BoolExpression(
            value    = (p[1] == 'true'),
            position = self._position(p),
        )

    def p_expression_int(self, p):
        """expr : NUMBER"""
        p[0] = IntExpression(
            value    = p[1],
            position = self._position(p),
        )
    
    def p_expression_uniop(self, p):
        """expr : DASH expr %prec UMINUS
                | TILD expr %prec UNEG
                | BANG expr"""

        p[0] = OpAppExpression(
            operator  = self.UNIOP[p[1]],
            arguments = [p[2]],
            position  = self._position(p),
        )

    def p_expression_binop(self, p):
        """expr : expr PLUS     expr
                | expr DASH     expr
                | expr STAR     expr
                | expr SLASH    expr
                | expr PCENT    expr
                | expr AMP      expr
                | expr PIPE     expr
                | expr HAT      expr
                | expr LTLT     expr
                | expr GTGT     expr

                | expr AMPAMP   expr
                | expr PIPEPIPE expr

                | expr EQEQ     expr
                | expr BANGEQ   expr
                | expr LT       expr
                | expr LTEQ     expr
                | expr GT       expr
                | expr GTEQ     expr"""

        p[0] = OpAppExpression(
            operator  = self.BINOP[p[2]],
            arguments = [p[1], p[3]],
            position  = self._position(p),
        )

    def p_expression_group(self, p):
        """expr : LPAREN expr RPAREN"""
        p[0] = p[2]

    def p_expression_addrof(self, p):
        """expr : AMP name %prec UADDR
                | AMP MUT name %prec UADDR"""
        p[0] = AddrOfExpression(
            name     = p[len(p)-1],
            mutable  = (len(p) == 4),
            position = self._position(p),
        )

    def p_expression_deref(self, p):
        """expr : STAR name %prec UDEREF"""
        p[0] = DerefExpression(
            name     = p[2],
            position = self._position(p),
        )

    def p_expression_call(self, p):
        """expr : name LPAREN exprs RPAREN"""
        p[0] = CallExpression(
            proc      = p[1],
            arguments = p[3],
            position  = self._position(p),
        )

    def p_expression_print(self, p):
        """expr : PRINT LPAREN expr RPAREN"""
        p[0] = PrintExpression(
            argument = p[3],
            position = self._position(p),
        )

    def p_exprs_1(self, p):
        """exprs_1 : expr
                   | exprs_1 COMMA expr"""
        if len(p) == 2:
            p[0] = [p[1]]
        else:
            p[0] = p[1]
            p[0].append(p[3])

    def p_exprs(self, p):
        """exprs :
                 | exprs_1"""
        p[0] = [] if len(p) == 1 else p[1]

    def p_stmt_vardecl(self, p):
        """stmt : VAR name EQ expr COLON type SEMICOLON"""
        p[0] = VarDeclStatement(
            name     = p[2],
            init     = p[4],
            type_    = p[6],
            position = self._position(p),
        )

    def p_stmt_assign(self, p):
        """stmt : name EQ expr SEMICOLON"""
        p[0] = AssignStatement(
            lhs      = p[1],
            rhs      = p[3],
            position = self._position(p),
        )

    def p_stmt_store(self, p):
        """stmt : STAR name EQ expr SEMICOLON"""
        p[0] = StoreStatement(
            name     = p[2],
            rhs      = p[4],
            position = self._position(p),
        )

    def p_stmt_expr(self, p):
        """stmt : expr SEMICOLON"""
        p[0] = ExprStatement(
            expression = p[1],
            position   = self._position(p),
        )

    def p_stmt_if(self, p):
        """stmt : IF LPAREN expr RPAREN sblock stmt_elif"""
        p[0] = IfStatement(
            condition = p[3],
            then      = p[5],
            else_     = p[6],
            position  = self._position(p),
         )
 
    def p_stmt_elif_empty(self, p):
        """stmt_elif : """
        p[0] = None

    def p_stmt_elif_else(self, p):
        """stmt_elif : ELSE sblock"""
        p[0] = p[2]

    def p_stmt_elif_elseif(self, p):
        """stmt_elif : ELSE IF LPAREN expr RPAREN sblock stmt_elif"""
        p[0] = IfStatement(
            condition = p[4],
            then      = p[6],
            else_     = p[7],
            position  = self._position(p),
        )

    def p_stmt_while(self, p):
        """stmt : WHILE LPAREN expr RPAREN sblock"""
        p[0] = WhileStatement(
            condition = p[3],
            body      = p[5],
            position  = self._position(p),
        )

    def p_stmt_break(self, p):
        """stmt : BREAK SEMICOLON"""
        p[0] = BreakStatement(position = self._position(p))

    def p_stmt_continue(self, p):
        """stmt : CONTINUE SEMICOLON"""
        p[0] = ContinueStatement(position = self._position(p))

    def p_stmt_return(self, p):
        """stmt : RETURN SEMICOLON
                | RETURN expr SEMICOLON"""
        p[0] = ReturnStatement(
            expr     = p[2] if len(p) == 4 else None,
            position = self._position(p),
        )

    def p_stmt_block(self, p):
        """stmt : sblock"""
        p[0] = p[1]

    def p_block(self, p):
        """sblock : LBRACE stmts RBRACE"""
        p[0] = BlockStatement(
            body     = p[2],
            position = self._position(p),
        )

    def p_stmts(self, p):
        """stmts :
                 | stmts stmt"""
        if len(p) == 1:
            p[0] = []
        else:
            p[0] = p[1]
            p[0].append(p[2])

    def p_stmts_error_skip_to_semicolon(self, p):
        """stmts : stmts error SEMICOLON"""
        p[0] = p[1]

    # ---- declarations
    def p_names(self, p):
        """names : name
                 | names COMMA name"""
        if len(p) == 2:
            p[0] = [p[1]]
        else:
            p[0] = p[1]
            p[0].append(p[3])

    def p_param(self, p):
        """param : names COLON type"""
        p[0] = (p[1], p[3])

    def p_params_1(self, p):
        """params_1 : param
                    | params_1 COMMA param"""
        if len(p) == 2:
            p[0] = [p[1]]
        else:
            p[0] = p[1]
            p[0].append(p[3])

    def p_params(self, p):
        """params :
                  | params_1"""
        p[0] = [] if len(p) == 1 else p[1]

    def p_rettype(self, p):
        """rettype :
                   | COLON type"""
        p[0] = None if len(p) == 1 else p[2]

    def p_procdecl(self, p):
        """procdecl : DEF name LPAREN params RPAREN rettype sblock"""
        p[0] = ProcDecl(
            name      = p[2],
            arguments = p[4],
            rettype   = p[6],
            body      = p[7],
            position  = self._position(p),
        )

    def p_globvardecl(self, p):
        """globvardecl : VAR name EQ expr COLON type SEMICOLON"""
        p[0] = GlobVarDecl(
            name     = p[2],
            init     = p[4],
            type_    = p[6],
            position = self._position(p),
        )

    def p_topdecl(self, p):
        """topdecl : procdecl
                   | globvardecl"""
        p[0] = p[1]

    def p_program(self, p):
        """program :
                   | program topdecl"""
        if len(p) == 1:
            p[0] = []
        else:
            p[0] = p[1]
            p[0].append(p[2])

    def p_error(self, p):
        if p:
            position = Range.of_position(
                p.lineno,
                self.lexer.column_of_pos(p.lexpos),
            )

            self.reporter(
                f'syntax error',
                position = position,
            )
            #self.parser.errok()
        else:
            self.reporter('syntax error at end of file')
